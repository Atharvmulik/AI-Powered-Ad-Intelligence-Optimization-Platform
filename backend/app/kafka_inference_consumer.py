
"""Kafka consumer for existing AdAI CTR, fraud, and recommendation inference."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from pydantic import ValidationError

from app.core.config import settings
from app.db.session import redis_client
from app.schemas.kafka_events import AdRawEvent
from app.synthetic.activity_window import ActivityWindow
from app.synthetic.ml_inference import (
    CTRInferenceAdapter,
    FraudPredictor,
    RecommendationEngine,
)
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


class KafkaInferenceConsumer:
    def __init__(self) -> None:
        self.consumer: AIOKafkaConsumer | None = None
        self.producer: AIOKafkaProducer | None = None

        # Existing model implementations. No model retraining.
        self.ctr_adapter: CTRInferenceAdapter | None = None
        self.fraud_predictor: FraudPredictor | None = None
        self.recommendation_engine: RecommendationEngine | None = None

        self.activity_window = ActivityWindow(window_seconds=300)

    async def start(self) -> None:
        if not settings.kafka_enabled:
            log.info("Kafka inference consumer disabled.")
            return

        self.ctr_adapter = CTRInferenceAdapter()
        self.fraud_predictor = FraudPredictor()
        self.recommendation_engine = RecommendationEngine()

        if (
            self.ctr_adapter.predictor is None
            or self.fraud_predictor.model is None
            or self.recommendation_engine.tf_idf is None
        ):
            raise RuntimeError(
                "One or more existing ML model artifacts failed to load."
            )

        self.producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            client_id="adai-inference-producer",
            enable_idempotence=True,
            acks="all",
            value_serializer=_json_bytes,
            key_serializer=lambda key: key.encode("utf-8"),
        )

        await self.producer.start()

        self.consumer = AIOKafkaConsumer(
            settings.kafka_raw_events_topic,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.kafka_inference_group_id,
            client_id="adai-inference-consumer",
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            value_deserializer=lambda value: json.loads(
                value.decode("utf-8")
            ),
        )

        await self.consumer.start()
        log.info(
            "Inference consumer started. Group=%s Topic=%s",
            settings.kafka_inference_group_id,
            settings.kafka_raw_events_topic,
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
        raw_message: Any,
        error: Exception,
    ) -> None:
        if self.producer is None:
            raise RuntimeError("Kafka producer unavailable.")

        payload = {
            "stage": "ml_inference",
            "event_id": (
                raw_message.get("event_id")
                if isinstance(raw_message, dict)
                else None
            ),
            "error": str(error),
            "source_topic": settings.kafka_raw_events_topic,
            "failed_at": time.time(),
            "raw_event": raw_message,
        }

        await self.producer.send_and_wait(
            settings.kafka_dlq_topic,
            payload,
            key=str(payload["event_id"] or "invalid-event"),
        )

    async def _get_cached_result(
        self,
        event_id: str,
    ) -> dict[str, Any] | None:
        try:
            value = await redis_client.get(
                f"adai:inference:result:{event_id}"
            )
            if value:
                return json.loads(value)
        except Exception:
            log.warning(
                "Inference result cache unavailable for event_id=%s",
                event_id,
                exc_info=True,
            )

        return None

    async def _cache_result(
        self,
        event_id: str,
        result: dict[str, Any],
    ) -> None:
        try: 
            await redis_client.set(
                f"adai:inference:result:{event_id}",
                _json_bytes(result).decode("utf-8"),
                ex=settings.kafka_inference_cache_ttl_seconds,
            )

        except Exception:
            log.warning(
                "Could not cache inference result for event_id=%s",
                event_id,
                exc_info=True,
            )

    def _infer(
        self,
        raw_event: AdRawEvent,
    ) -> dict[str, Any]:
        assert self.ctr_adapter is not None
        assert self.fraud_predictor is not None
        assert self.recommendation_engine is not None

        event = raw_event.model_dump(mode="python")

        # Generated runtime features are held in additional_context.
        context = event.get("additional_context") or {}
        event.update(context)

        # Fraud history is supplied by the producer when available.
        history = context.get("_fraud_history") or {}

        ctr_result = self.ctr_adapter.predict(event)
        if ctr_result is None:
            raise RuntimeError("CTR inference returned no result.")

        fraud_result = self.fraud_predictor.predict(event, history)
        if fraud_result is None:
            raise RuntimeError("Fraud inference returned no result.")

        recommendation_result = self.recommendation_engine.recommend(
            user_id=str(event["user_id"]),
            age=int(event.get("age") or 30),
            interests=str(event.get("interests") or ""),
            seen_ad_ids=context.get("_seen_ad_ids") or [],
        )
        if recommendation_result is None:
            raise RuntimeError("Recommendation inference returned no result.")

        total_latency = (
            float(ctr_result.get("inference_latency_ms") or 0)
            + float(fraud_result.get("inference_latency_ms") or 0)
            + float(recommendation_result.get("inference_latency_ms") or 0)
        )

        return {
            "schema_version": "1.0",
            "event_id": raw_event.event_id,
            "timestamp": raw_event.timestamp.isoformat(),
            "event": event,
            "ctr_result": ctr_result,
            "fraud_result": fraud_result,
            "recommendation_result": recommendation_result,
            "click_probability": float(
                ctr_result["click_probability"]
            ),
            "fraud_probability": float(
                fraud_result["fraud_score"]
            ),
            "recommendation_score": float(
                recommendation_result.get("recommendation_score")
                or recommendation_result.get("final_score")
                or 0.0
            ),
            "recommendation_explanation": recommendation_result.get(
                "explanation"
            ),
            "inference_latency_ms": total_latency,
            "model_version": "existing-models-v1",
        }

    async def _process_message(self, message: Any) -> None:
        if self.producer is None:
            raise RuntimeError("Inference producer unavailable.")

        raw = message.value

        try:
            validated_event = AdRawEvent.model_validate(raw)
        except ValidationError as exc:
            await self._send_dlq(raw, exc)
            
            await self.consumer.commit(
                {
                    TopicPartition(message.topic, message.partition):
                        OffsetAndMetadata(message.offset + 1, "")
                }
            )

            log.warning("Invalid raw event sent to DLQ.")
            return

        # Cache by event_id. If Kafka redelivers the message after a result
        # was computed, reuse the result rather than running models again.
        result = await self._get_cached_result(
            validated_event.event_id
        )

        if result is None:
            result = await asyncio.to_thread(
                self._infer,
                validated_event,
            )

            # Cache the prediction before publishing it. On a retry after a
            # successful inference, this avoids another model invocation.
            await self._cache_result(
                validated_event.event_id,
                result,
            )

        await self.producer.send_and_wait(
            settings.kafka_predictions_topic,
            result,
            key=validated_event.event_id,
        )

        # Offset is committed only after predictions were published.
        
        await self.consumer.commit(
            {
                TopicPartition(message.topic, message.partition):
                    OffsetAndMetadata(message.offset + 1, "")
            }
        )


        log.info(
            "Inference completed event_id=%s CTR=%.4f Fraud=%.4f",
            validated_event.event_id,
            result["click_probability"],
            result["fraud_probability"],
        )

    async def run(self) -> None:
        if self.consumer is None:
            return

        async for message in self.consumer:
            retries = 0

            while True:
                try:
                    await self._process_message(message)
                    break

                except Exception as exc:
                    retries += 1

                    if retries > settings.kafka_consumer_max_retries:
                        log.exception(
                            "Inference permanently failed event_id=%s",
                            message.value.get("event_id"),
                        )

                        await self._send_dlq(message.value, exc)
                        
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


kafka_inference_consumer = KafkaInferenceConsumer()
