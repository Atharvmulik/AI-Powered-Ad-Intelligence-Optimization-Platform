"""
Infrastructure settings (Redis / Kafka / response cache).

Follows the same convention as ``app/db/session.py``: read plain
environment variables after ``load_dotenv()``.

Environment variables
---------------------
REDIS_ENABLED                    : "true" / "false"  (default "false")
REDIS_URL                        : e.g. redis://127.0.0.1:6379/0
KAFKA_ENABLED                    : "true" / "false"  (default "false")
KAFKA_BOOTSTRAP_SERVERS          : e.g. 127.0.0.1:9092
INFRA_CHECK_TIMEOUT_SECONDS      : per-service health check timeout (default 3)

Response cache (Phase 2; only active when REDIS_ENABLED=true)
-------------------------------------------------------------
CACHE_ENABLED                    : "true" / "false"  (default "true")
CACHE_KEY_PREFIX                 : prefix for every cache key (default "adai:v1").
                                   Bump the version (v2, v3 ...) to discard all
                                   old cached data at once, e.g. after changing
                                   a response schema.
CACHE_OP_TIMEOUT_SECONDS         : max wait for one Redis cache command (default 1.0)
CACHE_FAILURE_COOLDOWN_SECONDS   : after a Redis failure, skip the cache for this
                                   long before trying again (default 10)

``app/event_bus.py`` also reads REDIS_ENABLED from here and reuses the shared
Redis client created in ``app/db/session.py``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

_TRUE_VALUES = {"1", "true", "yes", "on"}


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class InfraSettings:
    redis_enabled: bool
    redis_url: str

    kafka_enabled: bool
    kafka_bootstrap_servers: str

    # Phase 3: Kafka producer settings
    kafka_raw_events_topic: str
    kafka_client_id: str
    kafka_request_timeout_ms: int
    kafka_delivery_timeout_ms: int
    kafka_linger_ms: int
    kafka_max_batch_size: int

    # Phase 4 and Phase 5 Kafka settings
    kafka_predictions_topic: str
    kafka_dlq_topic: str
    kafka_inference_group_id: str
    kafka_persistence_group_id: str
    kafka_realtime_group_id: str
    kafka_consumer_max_retries: int
    kafka_consumer_retry_backoff_seconds: float
    kafka_inference_cache_ttl_seconds: int
    kafka_start_timeout_seconds: float
    kafka_send_timeout_seconds: float
    kafka_failure_cooldown_seconds: float
    kafka_persistence_batch_size: int
    kafka_persistence_batch_wait_ms: int

    infra_check_timeout_s: float

    cache_enabled: bool
    cache_key_prefix: str
    cache_op_timeout_s: float
    cache_failure_cooldown_s: float

def load_infra_settings() -> InfraSettings:
    return InfraSettings(
        redis_enabled=_env_flag("REDIS_ENABLED", False),
        redis_url=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),

        kafka_enabled=_env_flag("KAFKA_ENABLED", False),
        kafka_bootstrap_servers=os.getenv(
            "KAFKA_BOOTSTRAP_SERVERS",
            "127.0.0.1:9092",
        ),

        # Phase 3: Kafka producer settings
        kafka_raw_events_topic=os.getenv(
            "KAFKA_RAW_EVENTS_TOPIC",
            "ad.events.raw",
        ),
        kafka_client_id=os.getenv(
            "KAFKA_CLIENT_ID",
            "adai-event-producer",
        ),
        kafka_request_timeout_ms=int(
            os.getenv("KAFKA_REQUEST_TIMEOUT_MS", "40000")
        ),
        kafka_delivery_timeout_ms=int(
            os.getenv("KAFKA_DELIVERY_TIMEOUT_MS", "120000")
        ),
        kafka_linger_ms=int(
            os.getenv("KAFKA_LINGER_MS", "10")
        ),
        kafka_max_batch_size=int(
            os.getenv("KAFKA_MAX_BATCH_SIZE", "16384")
        ),
        kafka_predictions_topic=os.getenv(
            "KAFKA_PREDICTIONS_TOPIC",
            "ad.events.predictions",
        ),

        kafka_dlq_topic=os.getenv(
            "KAFKA_DLQ_TOPIC",
            "ad.events.dlq",
        ),

        kafka_inference_group_id=os.getenv(
            "KAFKA_INFERENCE_GROUP_ID",
            "adai-ml-inference",
        ),

        kafka_persistence_group_id=os.getenv(
            "KAFKA_PERSISTENCE_GROUP_ID",
            "adai-db-persistence",
        ),

        kafka_realtime_group_id=os.getenv(
            "KAFKA_REALTIME_GROUP_ID",
            "adai-realtime-updates",
        ),

        kafka_consumer_max_retries=int(
            os.getenv("KAFKA_CONSUMER_MAX_RETRIES", "3")
        ),

        kafka_consumer_retry_backoff_seconds=float(
            os.getenv("KAFKA_CONSUMER_RETRY_BACKOFF_SECONDS", "2")
        ),

                kafka_inference_cache_ttl_seconds=int(
            os.getenv("KAFKA_INFERENCE_CACHE_TTL_SECONDS", "900")
        ),

        kafka_start_timeout_seconds=_env_float("KAFKA_START_TIMEOUT_SECONDS", 10.0),
        kafka_send_timeout_seconds=_env_float("KAFKA_SEND_TIMEOUT_SECONDS", 5.0),
        kafka_failure_cooldown_seconds=_env_float("KAFKA_FAILURE_COOLDOWN_SECONDS", 10.0),
        kafka_persistence_batch_size=max(
            1, int(os.getenv("KAFKA_PERSISTENCE_BATCH_SIZE", "50"))
        ),
        kafka_persistence_batch_wait_ms=max(
            50, int(os.getenv("KAFKA_PERSISTENCE_BATCH_WAIT_MS", "500"))
        ),

        infra_check_timeout_s=_env_float(
            "INFRA_CHECK_TIMEOUT_SECONDS",
            3.0,
        ),

        cache_enabled=_env_flag("CACHE_ENABLED", True),
        cache_key_prefix=os.getenv(
            "CACHE_KEY_PREFIX",
            "adai:v1",
        ).strip().rstrip(":"),
        cache_op_timeout_s=_env_float(
            "CACHE_OP_TIMEOUT_SECONDS",
            1.0,
        ),
        cache_failure_cooldown_s=_env_float(
            "CACHE_FAILURE_COOLDOWN_SECONDS",
            10.0,
        ),
    )


# Import this object everywhere: ``from app.core.config import settings``
settings: InfraSettings = load_infra_settings()