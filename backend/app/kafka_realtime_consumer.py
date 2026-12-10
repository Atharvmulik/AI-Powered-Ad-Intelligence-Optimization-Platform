"""Kafka -> Redis real-time projection consumer.

This is a separate consumer group from persistence. Kafka retains the durable
record; Redis stores only a bounded, evictable live projection and Pub/Sub
notification. Redis write/publish failures leave the Kafka offset uncommitted.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from aiokafka import AIOKafkaConsumer
from aiokafka.structs import OffsetAndMetadata, TopicPartition

from app.core.config import settings
from app.core.metrics import (
    KAFKA_CONSUMER_MESSAGES_TOTAL, KAFKA_CONSUMER_PROCESSING_SECONDS,
    KAFKA_CONSUMER_RETRIES_TOTAL, REDIS_REALTIME_EVENT_PROCESSING_SECONDS,
    update_consumer_lag,
)
from app.services.realtime_updates_service import realtime_updates_service

log = logging.getLogger(__name__)


class KafkaRealtimeConsumer:
    def __init__(self, service=None) -> None:
        self.service = service or realtime_updates_service
        self.consumer: AIOKafkaConsumer | None = None

    async def start(self) -> None:
        if not settings.kafka_enabled or not settings.redis_enabled:
            log.info("Real-time consumer disabled (requires KAFKA_ENABLED and REDIS_ENABLED).")
            return
        self.consumer = AIOKafkaConsumer(
            settings.kafka_predictions_topic,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.kafka_realtime_group_id,
            client_id="adai-realtime-projection-consumer",
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )
        await self.consumer.start()
        log.info(
            "Real-time projection consumer started: topic=%s group=%s",
            settings.kafka_predictions_topic,
            settings.kafka_realtime_group_id,
        )

    async def stop(self) -> None:
        if self.consumer is not None:
            await self.consumer.stop()
            self.consumer = None

    async def process_message(self, message: Any) -> None:
        if self.consumer is None:
            raise RuntimeError("Real-time Kafka consumer is not started")
        started = time.perf_counter()
        try:
            try:
                payload = json.loads(message.value.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("prediction message must be a JSON object")
                projection_started = time.perf_counter()
                await self.service.process_prediction(payload)
                REDIS_REALTIME_EVENT_PROCESSING_SECONDS.observe(time.perf_counter() - projection_started)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                # The persistence consumer independently routes malformed durable
                # prediction messages to the DLQ. This projection group can skip it.
                log.error("Skipping invalid prediction in real-time projection: %s", exc)
                KAFKA_CONSUMER_MESSAGES_TOTAL.labels(
                    consumer="realtime_projection", outcome="invalid"
                ).inc()
            else:
                log.debug("Updated Redis real-time projection for event_id=%s", payload.get("event_id"))
                KAFKA_CONSUMER_MESSAGES_TOTAL.labels(
                    consumer="realtime_projection", outcome="processed"
                ).inc()

            # Commit only after Redis state and Pub/Sub notification succeeded.
            # Invalid messages are explicitly skipped; Redis failures propagate.
            await self.consumer.commit({
                TopicPartition(message.topic, message.partition):
                    OffsetAndMetadata(message.offset + 1, "")
            })
        finally:
            KAFKA_CONSUMER_PROCESSING_SECONDS.labels(
                consumer="realtime_projection"
            ).observe(time.perf_counter() - started)
            await update_consumer_lag(self.consumer, "realtime_projection")

    async def run(self) -> None:
        if self.consumer is None:
            return
        while True:
            batches = {}
            try:
                batches = await self.consumer.getmany(timeout_ms=1000, max_records=100)
                for tp, messages in batches.items():
                    for message in messages:
                        try:
                            await self.process_message(message)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            KAFKA_CONSUMER_RETRIES_TOTAL.labels(consumer="realtime_projection").inc()
                            log.exception(
                                "Redis projection failed; leaving offset uncommitted (topic=%s partition=%s offset=%s)",
                                message.topic, message.partition, message.offset,
                            )
                            self.consumer.seek(tp, message.offset)
                            await update_consumer_lag(self.consumer, "realtime_projection", min_interval=0)
                            await asyncio.sleep(2.0)
                            break
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Real-time consumer poll failed; retrying shortly")
                await asyncio.sleep(2.0)


kafka_realtime_consumer = KafkaRealtimeConsumer()
