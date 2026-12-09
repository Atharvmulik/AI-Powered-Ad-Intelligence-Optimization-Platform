
"""Kafka consumer that persists inference results through the existing writer."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.synthetic.db_writer import SyntheticEventWriter
from app.synthetic.event_generator import SyntheticEvent
from aiokafka.structs import OffsetAndMetadata, TopicPartition

log = logging.getLogger(__name__)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        default=lambda obj: obj.isoformat()
        if hasattr(obj, "isoformat")
        else str(obj),
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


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
            value_deserializer=lambda value: json.loads(
                value.decode("utf-8")
            ),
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

    async def run(self) -> None:
        if self.consumer is None:
            return

        async for message in self.consumer:
            payload = message.value
            retries = 0

            while True:
                try:
                    await self._persist(payload)

                    # DB transaction has committed. Commit Kafka offset after it.
                    
                    await self.consumer.commit(
                        {
                            TopicPartition(message.topic, message.partition):
                                OffsetAndMetadata(message.offset + 1, "")
                        }
                    )


                    log.info(
                        "Persisted prediction event_id=%s",
                        payload.get("event_id"),
                    )
                    break

                except Exception as exc:
                    retries += 1

                    if retries > settings.kafka_consumer_max_retries:
                        log.exception(
                            "Database persistence permanently failed event_id=%s",
                            payload.get("event_id"),
                        )

                        await self._send_dlq(payload, exc)

                        # Commit only after DLQ publication succeeded.
                        
                        await self.consumer.commit(
                            {
                                TopicPartition(message.topic, message.partition):
                                    OffsetAndMetadata(message.offset + 1, "")
                            }
                        )

                        break

                    await asyncio.sleep(
                        settings.kafka_consumer_retry_backoff_seconds
                        * retries
                    )


kafka_persistence_consumer = KafkaPersistenceConsumer()
