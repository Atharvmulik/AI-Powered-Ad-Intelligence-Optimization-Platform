import asyncio
import dataclasses
import json
import os
import uuid

from datetime import datetime, timezone

import pytest

from aiokafka import AIOKafkaConsumer, TopicPartition

from app.core.config import settings
from app.kafka_producer import kafka_event_producer
from app.synthetic.event_generator import SyntheticEvent


pytestmark = pytest.mark.skipif(
    os.getenv("KAFKA_ENABLED", "false").lower()
    not in {"1", "true", "yes", "on"},
    reason="Kafka is disabled. Set KAFKA_ENABLED=true to run this test.",
)


@pytest.mark.asyncio
async def test_synthetic_event_reaches_kafka(monkeypatch):

    # Create a unique event ID for this test
    event_id = f"test_{uuid.uuid4().hex}"

    # Construct an event using your actual SyntheticEvent schema
    sample_event = SyntheticEvent(
        event_id=event_id,
        event_type="click",
        timestamp=datetime.now(timezone.utc),

        user_id="test_user_001",
        session_id="test_session_001",

        ad_id="ad_test_001",
        campaign_id=1,

        age=22,
        interests="technology",
        device="desktop",
        os="windows",
        app="web",
        ip="127.0.0.1",
        channel="display",
        location="Pune",
        profile_name="test_profile",

        clicked=True,

        additional_context={
            "test": True,
        },
    )

        # Publish to a dedicated test topic so the real pipeline never processes this event.
    import app.kafka_producer as kafka_producer_module

    test_topic = "ad.events.test"
    monkeypatch.setattr(
        kafka_producer_module,
        "settings",
        dataclasses.replace(settings, kafka_raw_events_topic=test_topic),
    )

    await kafka_event_producer.start()


    consumer = AIOKafkaConsumer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id=f"adai-test-{uuid.uuid4().hex}",
        auto_offset_reset="latest",
        enable_auto_commit=False,
        value_deserializer=lambda raw: json.loads(
            raw.decode("utf-8")
        ),
    )

    try:
        await consumer.start()

        # Read exactly the published Kafka partition and offset
        # Publish using the public producer method
        result = await kafka_event_producer.publish_raw_event(sample_event)

        assert result["status"] == "published"
        assert result["topic"] == test_topic

        topic_partition = TopicPartition(
            result["topic"],
            result["partition"],
        )

        consumer.assign([topic_partition])

        consumer.seek(
            topic_partition,
            result["offset"],
        )

        record = await asyncio.wait_for(
            consumer.getone(topic_partition),
            timeout=10,
        )
        
        # Verify the received Kafka message
        assert record.value["event_id"] == event_id
        assert record.value["event_type"] == "click"
        assert record.value["user_id"] == "test_user_001"
        assert record.value["session_id"] == "test_session_001"
        assert record.value["ad_id"] == "ad_test_001"
        assert record.value["campaign_id"] == 1

        print("\nKafka message received successfully!")
        print("Topic:", result["topic"])
        print("Partition:", result["partition"])
        print("Offset:", result["offset"])
        print("Event ID:", record.value["event_id"])

    finally:
        await consumer.stop()
        await kafka_event_producer.stop()