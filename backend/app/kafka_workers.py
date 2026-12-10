
"""Entry point for AdAI Kafka inference and persistence workers."""

from __future__ import annotations

import asyncio
import logging

from app.core.config import settings
from app.core.metrics import start_worker_metrics_server
from app.kafka_inference_consumer import kafka_inference_consumer
from app.kafka_persistence_consumer import kafka_persistence_consumer
from app.kafka_realtime_consumer import kafka_realtime_consumer


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


async def main() -> None:
    if not settings.kafka_enabled:
        raise RuntimeError(
            "Kafka is disabled. Set KAFKA_ENABLED=true in .env."
        )

    start_worker_metrics_server()
    try:
        await kafka_inference_consumer.start()
        await kafka_persistence_consumer.start()
        await kafka_realtime_consumer.start()
        await asyncio.gather(
            kafka_inference_consumer.run(),
            kafka_persistence_consumer.run(),
            kafka_realtime_consumer.run(),
        )
    finally:
        await kafka_inference_consumer.stop()
        await kafka_persistence_consumer.stop()
        await kafka_realtime_consumer.stop()


if __name__ == "__main__":
    asyncio.run(main())
