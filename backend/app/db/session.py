"""
Async SQLAlchemy engine and session factory.

This module is the single source of truth for database connectivity.

Environment variables
---------------------
DATABASE_URL : str
    Async PostgreSQL DSN, e.g.
    postgresql+asyncpg://user:password@localhost:5432/adplatform

The Redis client is co-located here as an import-time singleton so every
service can access it from one place. The Kafka producer stub below is
still inactive (it is activated in a later phase).

Extra environment variables (see app/core/config.py)
----------------------------------------------------
REDIS_URL : str
    e.g. redis://localhost:6379/0 (default). The client connects lazily,
    so importing this module never fails when Redis is down.
"""

from __future__ import annotations

import os
from typing import AsyncGenerator

import redis.asyncio as aioredis

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool
from dotenv import load_dotenv

from app.core.config import settings

load_dotenv()
# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


DATABASE_URL: str = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise ValueError("DATABASE_URL environment variable is not set.")

import ssl

ssl_context = ssl.create_default_context()

engine: AsyncEngine = create_async_engine(
    DATABASE_URL,
    echo=False,
    pool_pre_ping=True,
    poolclass=NullPool,
    connect_args={
        "ssl": ssl_context
    }
)

# ---------------------------------------------------------------------------
# Session factory
# ---------------------------------------------------------------------------

AsyncSessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)


# ---------------------------------------------------------------------------
# FastAPI dependency
# ---------------------------------------------------------------------------

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Yield an async SQLAlchemy session and guarantee it is closed after use.

    Usage
    -----
    async def my_endpoint(db: AsyncSession = Depends(get_db)):
        ...
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ---------------------------------------------------------------------------
# Redis client  (single shared instance)
# ---------------------------------------------------------------------------
# redis.asyncio replaces the old ``aioredis`` package (now part of redis-py).
# from_url() does NOT open a connection; the first command does. Short
# timeouts keep a stopped Redis from freezing API requests.
#
# decode_responses=True -> GET returns ``str`` (not ``bytes``), matching
# app/event_bus.py. Service stubs that call ``value.decode()`` must be
# adjusted when caching is implemented.

redis_client: aioredis.Redis = aioredis.from_url(
    settings.redis_url,
    encoding="utf-8",
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
)


# ---------------------------------------------------------------------------
# Kafka producer stub  (Kafka-ready)
# ---------------------------------------------------------------------------
# Activated in a later phase (Kafka producer). Settings live in app/core/config.py.
#
# from aiokafka import AIOKafkaProducer
# import json
#
# KAFKA_BOOTSTRAP: str = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
#
# async def get_kafka_producer() -> AsyncGenerator[AIOKafkaProducer, None]:
#     producer = AIOKafkaProducer(
#         bootstrap_servers=KAFKA_BOOTSTRAP,
#         value_serializer=lambda v: json.dumps(v).encode("utf-8"),
#     )
#     await producer.start()
#     try:
#         yield producer
#     finally:
#         await producer.stop()