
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
from app.core.metrics import (
    KAFKA_CONSUMER_MESSAGES_TOTAL, KAFKA_CONSUMER_PROCESSING_SECONDS,
    KAFKA_CONSUMER_RETRIES_TOTAL, KAFKA_DLQ_MESSAGES_TOTAL,
    KAFKA_ML_INFERENCE_SECONDS, update_consumer_lag,
    instrument_inference,
)
from app.core.cache import cache_get, cache_set
from app.kafka_producer import json_serializer
from app.schemas.kafka_events import AdRawEvent
from app.synthetic.activity_window import ActivityWindow
from app.synthetic.ml_inference import (
    CTRInferenceAdapter,
    FraudPredictor,
    RecommendationEngine,
)
from aiokafka.structs import OffsetAndMetadata, TopicPartition

log = logging.getLogger(__name__)


_json_bytes = json_serializer  # NumPy-safe, NaN-safe (shared with the producer)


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
        self.ctr_adapter.predict = instrument_inference("ctr", self.ctr_adapter.predict)
        self.fraud_predictor.predict = instrument_inference("fraud", self.fraud_predictor.predict)
        self.recommendation_engine.recommend = instrument_inference("recommendation", self.recommendation_engine.recommend)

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
        KAFKA_DLQ_MESSAGES_TOTAL.labels(stage="ml_inference").inc()

    async def _dlq_until_sent(self, payload: Any, error: Exception) -> None:
        """Send to the DLQ. If the DLQ itself is unreachable, wait and retry instead of crashing."""
        delay = 1.0
        while True:
            try:
                await self._send_dlq(payload, error)
                return
            except Exception:
                log.exception("DLQ publish failed; retrying in %.0fs", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

    @staticmethod
    def _dlq_payload(message: Any) -> Any:
        """Decoded JSON when possible (keeps event_id visible in the DLQ), else the raw text."""
        text = message.value.decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except ValueError:
            return text

    async def _get_cached_result(
        self,
        event_id: str,
    ) -> dict[str, Any] | None:
        value = await cache_get(f"inference:result:{event_id}")
        if value:
            try:
                return json.loads(value)
            except ValueError:
                log.warning("Discarding unreadable inference cache entry for event_id=%s", event_id)
        return None

    async def _cache_result(
        self,
        event_id: str,
        result: dict[str, Any],
    ) -> None:
        try:
            await cache_set(
                f"inference:result:{event_id}",
                _json_bytes(result).decode("utf-8"),
                settings.kafka_inference_cache_ttl_seconds,
            )
        except Exception:
            log.warning("Could not cache inference result for event_id=%s", event_id, exc_info=True)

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
            "model_version": "synthetic-v1.0",  # same value the database stores
        }

    async def _process_message(self, message: Any) -> None:
        if self.producer is None:
            raise RuntimeError("Inference producer unavailable.")

        try:
            raw = json.loads(message.value.decode("utf-8"))
        except Exception as exc:
            # Not valid UTF-8 / JSON: park it in the DLQ and move on (never crash the worker).
            await self._dlq_until_sent(message.value.decode("utf-8", errors="replace"), exc)
            await self.consumer.commit(
                {
                    TopicPartition(message.topic, message.partition):
                        OffsetAndMetadata(message.offset + 1, "")
                }
            )
            log.warning(
                "Undecodable raw message sent to DLQ (partition=%s offset=%s).",
                message.partition,
                message.offset,
            )
            return

        try:
            validated_event = AdRawEvent.model_validate(raw)
        except ValidationError as exc:
            await self._dlq_until_sent(raw, exc)
            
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
            inference_started = time.perf_counter()
            try:
                result = await asyncio.to_thread(
                    self._infer,
                    validated_event,
                )
            finally:
                KAFKA_ML_INFERENCE_SECONDS.observe(time.perf_counter() - inference_started)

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

    async def _handle(self, message: Any) -> None:
        """Process one message with retries and record processing metrics."""
        started = time.perf_counter()
        retries = 0
        try:
            while True:
                try:
                    await self._process_message(message)
                    KAFKA_CONSUMER_MESSAGES_TOTAL.labels(
                        consumer="ml_inference", outcome="processed"
                    ).inc()
                    return
                except Exception as exc:
                    retries += 1
                    KAFKA_CONSUMER_RETRIES_TOTAL.labels(consumer="ml_inference").inc()
                    if retries > settings.kafka_consumer_max_retries:
                        log.exception(
                            "Inference permanently failed (partition=%s offset=%s)",
                            message.partition,
                            message.offset,
                        )
                        await self._dlq_until_sent(self._dlq_payload(message), exc)
                        await self.consumer.commit(
                            {
                                TopicPartition(message.topic, message.partition):
                                    OffsetAndMetadata(message.offset + 1, "")
                            }
                        )
                        KAFKA_CONSUMER_MESSAGES_TOTAL.labels(
                            consumer="ml_inference", outcome="dead_lettered"
                        ).inc()
                        return
                    await asyncio.sleep(
                        settings.kafka_consumer_retry_backoff_seconds * retries
                    )
        finally:
            KAFKA_CONSUMER_PROCESSING_SECONDS.labels(
                consumer="ml_inference"
            ).observe(time.perf_counter() - started)
            if self.consumer is not None:
                await update_consumer_lag(self.consumer, "ml_inference")

    async def run(self) -> None:
        if self.consumer is None:
            return

        while True:
            try:
                async for message in self.consumer:
                    await self._handle(message)
                return  # the consumer was stopped
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Inference consumer loop error; resuming in 5s")
                await asyncio.sleep(5)

kafka_inference_consumer = KafkaInferenceConsumer()
