"""
Connection health checks for Redis and Kafka.

Three callers share these functions so the logic exists only once:
  * ``app/main.py`` lifespan   -> logs the result at startup (never blocks or crashes the app)
  * ``GET /health/infra``      -> JSON status (plus cache hit/miss counters) for curl / browser
  * ``python -m app.scripts.check_infra`` -> command-line check

Each check returns a plain dict:
    {"status": "up" | "down" | "disabled", ...details...}
and never raises, so a missing Redis/Kafka cannot break the API.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

from app.core.cache import cache_stats
from app.core.config import settings
from app.db.session import redis_client


async def check_redis() -> Dict[str, Any]:
    if not settings.redis_enabled:
        return {"status": "disabled", "detail": "REDIS_ENABLED is not true"}

    started = time.perf_counter()
    try:
        # PING alone decides up/down.
        await asyncio.wait_for(redis_client.ping(), timeout=settings.infra_check_timeout_s)
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
    except Exception as exc:  # noqa: BLE001 - a health check must never raise
        return {
            "status": "down",
            "url": settings.redis_url,
            "error": f"{type(exc).__name__}: {exc}",
        }

    # The version is only nice-to-have: some hosted Redis plans restrict INFO,
    # and that must not turn a working connection into "down".
    version = None
    try:
        info = await asyncio.wait_for(
            redis_client.info("server"), timeout=settings.infra_check_timeout_s
        )
        version = info.get("redis_version")
    except Exception:  # noqa: BLE001
        pass

    return {
        "status": "up",
        "url": settings.redis_url,
        "version": version,
        "latency_ms": latency_ms,
    }


async def check_kafka() -> Dict[str, Any]:
    if not settings.kafka_enabled:
        return {"status": "disabled", "detail": "KAFKA_ENABLED is not true"}

    # Imported here so the API still starts if aiokafka were ever missing.
    from aiokafka.admin import AIOKafkaAdminClient  # noqa: PLC0415

    timeout = settings.infra_check_timeout_s
    started = time.perf_counter()
    admin = AIOKafkaAdminClient(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        request_timeout_ms=int(timeout * 1000),
    )
    try:
        await asyncio.wait_for(admin.start(), timeout=timeout)
        topics = await asyncio.wait_for(admin.list_topics(), timeout=timeout)
        return {
            "status": "up",
            "bootstrap_servers": settings.kafka_bootstrap_servers,
            "topic_count": len(topics),
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    except Exception as exc:  # noqa: BLE001 - a health check must never raise
        return {
            "status": "down",
            "bootstrap_servers": settings.kafka_bootstrap_servers,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        try:
            await asyncio.wait_for(admin.close(), timeout=timeout)
        except Exception:  # noqa: BLE001
            pass


async def check_all() -> Dict[str, Any]:
    redis_result, kafka_result = await asyncio.gather(check_redis(), check_kafka())
    return {"redis": redis_result, "kafka": kafka_result}


async def infra_health_endpoint() -> Dict[str, Any]:
    """Handler for GET /health/infra (service status + response-cache counters)."""
    result = await check_all()
    result["cache"] = cache_stats()
    return result