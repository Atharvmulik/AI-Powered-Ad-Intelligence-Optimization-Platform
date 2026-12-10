"""Unit tests for the Redis real-time projection (no live Redis/Kafka required)."""
from __future__ import annotations

import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/adai_test",
)
os.environ.setdefault("REDIS_ENABLED", "true")

import pytest

from app.event_bus import AIInsightPredictionBus, REALTIME_UPDATES_CHANNEL
from app.services.realtime_updates_service import RealtimeUpdatesService


class FakeRedis:
    def __init__(self, result=None):
        self.result = result or [1, 12, 4, 2, 12, "0.42", "1.2"]
        self.eval_calls = []

    async def eval(self, *args):
        self.eval_calls.append(args)
        return self.result


class FakeBus:
    def __init__(self, error=None):
        self.messages = []
        self.error = error

    async def publish(self, payload, channel, require_redis=False):
        if self.error:
            raise self.error
        self.messages.append((payload, channel, require_redis))
        return 2


def test_prediction_updates_redis_and_publishes_to_shared_event_bus():
    import asyncio
    redis = FakeRedis()
    bus = FakeBus()
    service = RealtimeUpdatesService(redis=redis, event_bus=bus)

    result = asyncio.run(service.process_prediction({
        "event_id": "evt-001",
        "timestamp": "2026-12-10T08:00:00Z",
        "event": {
            "event_type": "click",
            "user_id": "u-1",
            "ad_id": "ad-1",
            "campaign_id": 7,
            "clicked": True,
        },
        "click_probability": 0.42,
        "fraud_probability": 0.91,
        "recommendation_score": 0.8,
        "inference_latency_ms": 14.2,
    }))

    assert result["type"] == "ad_event_update"
    assert result["event"]["event_id"] == "evt-001"
    assert result["event"]["fraud_detected"] is True
    assert result["metrics"]["total_events"] == 12
    assert result["metrics"]["events_per_second"] == 1.2
    assert len(redis.eval_calls) == 1
    assert bus.messages[0][1] == REALTIME_UPDATES_CHANNEL
    assert bus.messages[0][2] is True


def test_prediction_without_event_id_is_rejected_before_redis_write():
    import asyncio
    redis = FakeRedis()
    service = RealtimeUpdatesService(redis=redis, event_bus=FakeBus())

    with pytest.raises(ValueError, match="event_id"):
        asyncio.run(service.process_prediction({"event": {"event_type": "click"}}))

    assert redis.eval_calls == []


def test_pubsub_failure_propagates_so_kafka_offset_can_remain_uncommitted():
    import asyncio
    redis = FakeRedis()
    bus = FakeBus(error=ConnectionError("Redis Pub/Sub unavailable"))
    service = RealtimeUpdatesService(redis=redis, event_bus=bus)

    with pytest.raises(ConnectionError):
        asyncio.run(service.process_prediction({
            "event_id": "evt-002",
            "event": {"event_type": "impression", "clicked": False},
            "click_probability": 0.2,
            "fraud_probability": 0.1,
        }))

    # The Redis script may already have recorded the event. Its event_id-based
    # dedupe marker makes Kafka redelivery safe before the Pub/Sub retry.
    assert len(redis.eval_calls) == 1


def test_event_bus_local_fallback_is_channel_scoped():
    bus = AIInsightPredictionBus()
    bus._redis_client = None
    realtime_queue = bus.subscribe(REALTIME_UPDATES_CHANNEL)
    insight_queue = bus.subscribe()

    import asyncio

    asyncio.run(bus.publish({"type": "test"}, channel=REALTIME_UPDATES_CHANNEL))

    assert realtime_queue.qsize() == 1
    assert insight_queue.qsize() == 0
    bus.unsubscribe(realtime_queue)
    bus.unsubscribe(insight_queue)


def test_require_redis_does_not_silently_use_local_fallback():
    bus = AIInsightPredictionBus()
    bus._redis_client = None
    import asyncio

    with pytest.raises(RuntimeError, match="Redis is required"):
        asyncio.run(bus.publish(
            {"type": "test"},
            channel=REALTIME_UPDATES_CHANNEL,
            require_redis=True,
        ))

class FakeKafkaConsumer:
    def __init__(self):
        self.commits = []

    async def commit(self, offsets):
        self.commits.append(offsets)


class FakeMessage:
    topic = "ad.events.predictions"
    partition = 0
    offset = 9
    value = b'{"event_id":"evt-commit","event":{"clicked":false},"click_probability":0.1,"fraud_probability":0.1}'


def test_realtime_consumer_commits_after_redis_projection_succeeds():
    import asyncio
    from app.kafka_realtime_consumer import KafkaRealtimeConsumer

    class Service:
        async def process_prediction(self, payload):
            assert payload["event_id"] == "evt-commit"

    worker = KafkaRealtimeConsumer(service=Service())
    fake_consumer = FakeKafkaConsumer()
    worker.consumer = fake_consumer
    asyncio.run(worker.process_message(FakeMessage()))

    assert len(fake_consumer.commits) == 1


def test_realtime_consumer_does_not_commit_when_redis_projection_fails():
    import asyncio
    from app.kafka_realtime_consumer import KafkaRealtimeConsumer

    class Service:
        async def process_prediction(self, payload):
            raise ConnectionError("Redis unavailable")

    worker = KafkaRealtimeConsumer(service=Service())
    fake_consumer = FakeKafkaConsumer()
    worker.consumer = fake_consumer

    with pytest.raises(ConnectionError):
        asyncio.run(worker.process_message(FakeMessage()))

    assert fake_consumer.commits == []
