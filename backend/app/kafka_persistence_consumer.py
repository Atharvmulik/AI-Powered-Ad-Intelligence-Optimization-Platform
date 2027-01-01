
"""Kafka consumer that persists inference results through the existing writer."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import time
from datetime import datetime
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from aiokafka.errors import ConsumerStoppedError
from sqlalchemy import text

from app.core.config import settings
from app.core.metrics import (
    DB_PERSISTENCE_SECONDS, KAFKA_CONSUMER_MESSAGES_TOTAL,
    KAFKA_CONSUMER_PROCESSING_SECONDS, KAFKA_CONSUMER_RETRIES_TOTAL,
    KAFKA_DLQ_MESSAGES_TOTAL, update_consumer_lag,
    instrument_writer,
)
from app.db.session import AsyncSessionLocal
from app.kafka_producer import json_serializer
from app.synthetic.db_writer import SyntheticEventWriter
from app.synthetic.event_generator import SyntheticEvent
from aiokafka.structs import OffsetAndMetadata, TopicPartition

log = logging.getLogger(__name__)


_json_bytes = json_serializer  # NumPy-safe, NaN-safe (shared with the producer)


class KafkaPersistenceConsumer:
    def __init__(self) -> None:
        self.consumer: AIOKafkaConsumer | None = None
        self.producer: AIOKafkaProducer | None = None

    async def start(self) -> None:
        if not settings.kafka_enabled:
            log.info("Kafka persistence consumer disabled.")
            return

        self.producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            client_id="adai-persistence-dlq-producer",
            enable_idempotence=True,
            acks="all",
            value_serializer=_json_bytes,
            key_serializer=lambda key: key.encode("utf-8"),
        )
        await self.producer.start()

        self.consumer = AIOKafkaConsumer(
            settings.kafka_predictions_topic,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.kafka_persistence_group_id,
            client_id="adai-persistence-consumer",
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )

        await self.consumer.start()

        log.info(
            "Persistence consumer started. Group=%s Topic=%s",
            settings.kafka_persistence_group_id,
            settings.kafka_predictions_topic,
        )

    async def stop(self) -> None:
        if self.consumer is not None:
            await self.consumer.stop()
            self.consumer = None

        if self.producer is not None:
            await self.producer.stop()
            self.producer = None

    async def _send_dlq(
        self,
        payload: dict[str, Any],
        error: Exception,
    ) -> None:
        if self.producer is None:
            raise RuntimeError("DLQ producer unavailable.")

        dlq_payload = {
            "stage": "database_persistence",
            "event_id": payload.get("event_id"),
            "error": str(error),
            "source_topic": settings.kafka_predictions_topic,
            "failed_at": time.time(),
            "raw_prediction": payload,
        }

        await self.producer.send_and_wait(
            settings.kafka_dlq_topic,
            dlq_payload,
            key=str(payload.get("event_id") or "invalid-event"),
        )

    @staticmethod
    def _to_synthetic_event(
        payload: dict[str, Any],
    ) -> SyntheticEvent:
        event_data = payload.get("event")
        if not isinstance(event_data, dict):
            raise ValueError("Prediction payload has no event object.")

        event_id = payload.get("event_id")
        if not event_id:
            raise ValueError("Prediction payload has no event_id.")

        ctr_result = payload.get("ctr_result")
        fraud_result = payload.get("fraud_result")
        recommendation_result = payload.get("recommendation_result")

        if not isinstance(ctr_result, dict):
            raise ValueError("CTR result missing or invalid.")

        if not isinstance(fraud_result, dict):
            raise ValueError("Fraud result missing or invalid.")

        if not isinstance(recommendation_result, dict):
            raise ValueError("Recommendation result missing or invalid.")

        timestamp = event_data.get("timestamp")
        if isinstance(timestamp, str):
            timestamp = datetime.fromisoformat(
                timestamp.replace("Z", "+00:00")
            )

        if not isinstance(timestamp, datetime):
            raise ValueError("Event timestamp is invalid.")

        # The existing dataclass is used as a transport object for the
        # SyntheticEventWriter; model inference is not performed here.
        return SyntheticEvent(
            event_id=str(event_id),
            event_type=str(event_data["event_type"]),
            timestamp=timestamp,
            user_id=str(event_data["user_id"]),
            session_id=str(event_data["session_id"]),
            ad_id=str(event_data["ad_id"]),
            campaign_id=int(event_data["campaign_id"]),
            age=int(event_data.get("age") or 30),
            interests=str(event_data.get("interests") or ""),
            device=str(event_data.get("device") or "desktop"),
            os=str(event_data.get("os") or "windows"),
            app=str(event_data.get("app") or "browser"),
            ip=str(event_data.get("ip") or "0.0.0.0"),
            channel=str(event_data.get("channel") or "search"),
            location=str(event_data.get("location") or "unknown"),
            profile_name=str(event_data.get("profile_name") or "normal"),
            clicked=bool(event_data.get("clicked", False)),
            ctr_result=ctr_result,
            fraud_result=fraud_result,
            recommendation_result=recommendation_result,
            recommendation_explanation=payload.get(
                "recommendation_explanation"
            ),
            click_probability=float(payload["click_probability"]),
            fraud_probability=float(payload["fraud_probability"]),
            recommendation_score=float(payload["recommendation_score"]),
            inference_latency_ms=float(
                payload.get("inference_latency_ms") or 0.0
            ),
            additional_context=event_data.get("additional_context") or {},
        )

    async def _persist(self, payload: dict[str, Any]) -> None:
        event = self._to_synthetic_event(payload)

        async with AsyncSessionLocal() as session:
            writer = SyntheticEventWriter(
                session=session,
                batch_size=1,
                fraud_event_threshold=0.50,
                strict=True,
            )

            # Writer commits the PostgreSQL transaction before returning.
            await writer.write([event])

    async def _dlq_until_sent(self, payload: Any, error: Exception) -> None:
        """Send to the DLQ. If the DLQ itself is unreachable, wait and retry instead of crashing."""
        if not isinstance(payload, dict):
            payload = {"raw_text": payload}
        delay = 1.0
        while True:
            try:
                await self._send_dlq(payload, error)
                return
            except Exception:
                log.exception("DLQ publish failed; retrying in %.0fs", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

    async def _db_alive(self) -> bool:
        try:
            async with AsyncSessionLocal() as session:
                await session.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    async def _persist_batch(self, events: list[SyntheticEvent]) -> None:
        """Write many events in ONE transaction / ONE database connection."""
        started = time.perf_counter()
        try:
            async with AsyncSessionLocal() as session:
                writer = SyntheticEventWriter(
                    session=session,
                    batch_size=len(events),
                    fraud_event_threshold=0.50,
                    strict=True,
                )
                writer.write = instrument_writer(writer.write)
                await writer.write(events)
        finally:
            DB_PERSISTENCE_SECONDS.observe(time.perf_counter() - started)

    async def _persist_single_with_retries(self, payload: dict[str, Any]) -> None:
        retries = 0
        while True:
            try:
                await self._persist(payload)
                return
            except Exception as exc:
                retries += 1
                KAFKA_CONSUMER_RETRIES_TOTAL.labels(consumer="database_persistence").inc()
                if retries > settings.kafka_consumer_max_retries:
                    log.exception(
                        "Database persistence permanently failed event_id=%s",
                        payload.get("event_id"),
                    )
                    await self._dlq_until_sent(payload, exc)
                    return
                await asyncio.sleep(
                    settings.kafka_consumer_retry_backoff_seconds * retries
                )

    async def _process_batches(self, batches: dict[Any, list[Any]]) -> None:
        good: list[tuple[dict[str, Any], SyntheticEvent]] = []
        total = 0

        for messages in batches.values():
            for message in messages:
                total += 1
                try:
                    payload = json.loads(message.value.decode("utf-8"))
                    good.append((payload, self._to_synthetic_event(payload)))
                except Exception as exc:
                    # A bad message (not JSON / missing fields) can never succeed: DLQ it now.
                    await self._dlq_until_sent(
                        message.value.decode("utf-8", errors="replace"), exc
                    )

        if good:
            try:
                await self._persist_batch([event for _, event in good])
            except Exception as exc:
                if not await self._db_alive():
                    # Infrastructure problem: never dead-letter good data.
                    # run() rewinds to these offsets and retries later.
                    raise RuntimeError("Database unavailable; batch will be retried.") from exc
                log.warning(
                    "Batch of %d events failed (%s); retrying one by one to isolate the bad event(s).",
                    len(good),
                    exc,
                )
                for payload, _ in good:
                    await self._persist_single_with_retries(payload)

        # Every message in the batch is now stored or in the DLQ:
        # commit the highest offset of each partition once.
        await self.consumer.commit(
            {
                tp: OffsetAndMetadata(messages[-1].offset + 1, "")
                for tp, messages in batches.items()
            }
        )
        KAFKA_CONSUMER_MESSAGES_TOTAL.labels(
            consumer="database_persistence", outcome="processed"
        ).inc(total)
        log.info("Persisted batch: %d messages (%d valid)", total, len(good))

    async def run(self) -> None:
        if self.consumer is None:
            return

        while True:
            batches: dict[Any, list[Any]] = {}
            started = time.perf_counter()
            try:
                batches = await self.consumer.getmany(
                    timeout_ms=settings.kafka_persistence_batch_wait_ms,
                    max_records=settings.kafka_persistence_batch_size,
                )
                if batches:
                    await self._process_batches(batches)
            except asyncio.CancelledError:
                raise
            except ConsumerStoppedError:
                return
            except Exception:
                log.exception("Persistence batch failed; rewinding and retrying in 5s")
                # Rewind so the uncommitted messages are fetched again (never skipped).
                for tp, messages in batches.items():
                    self.consumer.seek(tp, messages[0].offset)
                await asyncio.sleep(5)
            finally:
                KAFKA_CONSUMER_PROCESSING_SECONDS.labels(
                    consumer="database_persistence"
                ).observe(time.perf_counter() - started)
                if self.consumer is not None:
                    await update_consumer_lag(self.consumer, "database_persistence")

kafka_persistence_consumer = KafkaPersistenceConsumer()
