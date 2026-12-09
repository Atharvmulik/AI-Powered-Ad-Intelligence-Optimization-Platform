"""
Redis response cache for read-heavy service methods (cache-aside pattern).

How it works
------------
1. A request calls a cached service method, e.g. ``DashboardService.get_overview``.
2. The wrapper builds a key (``adai:v1:dashboard:get_overview:-``) and asks Redis.
3. HIT  -> the stored JSON is turned back into the pydantic response and returned.
          No database query runs.
4. MISS -> the real method runs (Neon PostgreSQL), the result is stored in Redis
          with a TTL (time-to-live), then returned.
5. After the TTL, Redis deletes the key by itself, so the next request is a MISS
   and the data is refreshed.

Safety rules built in
---------------------
* Redis is OPTIONAL. Any Redis error is swallowed: the real method simply runs.
* Circuit breaker: after one Redis failure the cache is skipped for
  ``CACHE_FAILURE_COOLDOWN_SECONDS`` so a dead Redis never slows requests down.
* Single-flight: if many requests miss the same key at once, only ONE of them
  queries the database; the others wait and then read the fresh cache entry.
* A corrupt or outdated cache entry is deleted and recomputed.
* Exceptions raised by the real method are never cached.

Public API
----------
apply_cache(cls, namespace, ttls)  wrap listed methods of a service class
cache_get / cache_set              plain string get/set (used by the service stubs)
cache_invalidate(*prefixes)        delete every key under the given prefixes
cache_stats()                      hit / miss counters (shown at GET /health/infra)
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import importlib
import inspect
import logging
import time
import typing
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from pydantic import TypeAdapter

from app.core.config import settings
from app.db.session import redis_client

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

_stats: Dict[str, int] = {
    "hits": 0,          # served from Redis, no database query
    "misses": 0,        # database query was needed (result then stored)
    "bypassed": 0,      # cache skipped (disabled or Redis recently failed)
    "errors": 0,        # Redis commands that failed
    "invalidations": 0, # keys deleted by cache_invalidate()
}
_down_until: float = 0.0  # monotonic time until which the cache is skipped


def _full_key(key: str) -> str:
    return f"{settings.cache_key_prefix}:{key}"


def cache_active() -> bool:
    """True when caching is configured on AND Redis has not failed recently."""
    return (
        settings.redis_enabled
        and settings.cache_enabled
        and time.monotonic() >= _down_until
    )


def _trip(operation: str, exc: BaseException) -> None:
    """Record a Redis failure and open the circuit breaker."""
    global _down_until
    _stats["errors"] += 1
    now = time.monotonic()
    if now >= _down_until:  # log once per cooldown, not once per request
        logger.warning(
            "Redis cache %s failed (%s: %s). Bypassing the cache for %.0fs; "
            "requests go straight to PostgreSQL.",
            operation, type(exc).__name__, exc, settings.cache_failure_cooldown_s,
        )
    _down_until = now + settings.cache_failure_cooldown_s


# ---------------------------------------------------------------------------
# Plain string helpers (never raise)
# ---------------------------------------------------------------------------

async def cache_get(key: str) -> Optional[str]:
    """Return the cached string, or None on a miss / when Redis is unavailable."""
    if not cache_active():
        return None
    try:
        return await asyncio.wait_for(
            redis_client.get(_full_key(key)), timeout=settings.cache_op_timeout_s
        )
    except Exception as exc:  # noqa: BLE001 - cache must never break a request
        _trip("GET", exc)
        return None


async def cache_set(key: str, value: str, ttl_seconds: int = 30) -> None:
    """Store a string with a TTL (SET ... EX). Silently does nothing if Redis is unavailable."""
    if not cache_active():
        return
    try:
        await asyncio.wait_for(
            redis_client.set(_full_key(key), value, ex=int(ttl_seconds)),
            timeout=settings.cache_op_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001
        _trip("SET", exc)


async def cache_delete(key: str) -> None:
    if not cache_active():
        return
    try:
        await asyncio.wait_for(
            redis_client.delete(_full_key(key)), timeout=settings.cache_op_timeout_s
        )
    except Exception as exc:  # noqa: BLE001
        _trip("DEL", exc)


async def cache_invalidate(*prefixes: str) -> int:
    """
    Delete every cached key that starts with one of ``prefixes``
    (for example ``"dashboard:"``). Call this after a database WRITE so readers
    do not see stale data. Returns the number of keys deleted.
    """
    if not cache_active():
        return 0

    async def _run() -> int:
        deleted = 0
        for prefix in prefixes:
            keys = [k async for k in redis_client.scan_iter(
                match=f"{_full_key(prefix)}*", count=200)]
            if keys:
                deleted += await redis_client.delete(*keys)
        return deleted

    try:
        deleted = await asyncio.wait_for(_run(), timeout=settings.cache_op_timeout_s * 3)
        _stats["invalidations"] += deleted
        return deleted
    except Exception as exc:  # noqa: BLE001
        _trip("INVALIDATE", exc)
        return 0


def cache_stats() -> Dict[str, Any]:
    """Counters for GET /health/infra. Resets when the API process restarts."""
    lookups = _stats["hits"] + _stats["misses"]
    return {
        "enabled": settings.redis_enabled and settings.cache_enabled,
        "active": cache_active(),
        **_stats,
        "hit_ratio": round(_stats["hits"] / lookups, 3) if lookups else None,
    }


# ---------------------------------------------------------------------------
# Single-flight: one database load per key at a time
# ---------------------------------------------------------------------------

class _SingleFlight:
    def __init__(self) -> None:
        self._entries: Dict[str, list] = {}  # key -> [lock, waiters]

    @asynccontextmanager
    async def hold(self, key: str):
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = [asyncio.Lock(), 0]
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0:  # nobody else is waiting: forget the lock
                self._entries.pop(key, None)


_flight = _SingleFlight()


# ---------------------------------------------------------------------------
# Method wrapper
# ---------------------------------------------------------------------------

def _build_key(namespace: str, name: str, sig: inspect.Signature,
               self_obj: Any, args: tuple, kwargs: dict) -> str:
    """e.g. dashboard:get_top_ads:limit=10 (long argument lists are hashed)."""
    bound = sig.bind(self_obj, *args, **kwargs)
    bound.apply_defaults()
    parts = [f"{k}={v!r}" for k, v in list(bound.arguments.items())[1:]]  # skip self
    arg_sig = ",".join(parts) or "-"
    if len(arg_sig) > 60:
        arg_sig = hashlib.sha1(arg_sig.encode()).hexdigest()[:16]
    return f"{namespace}:{name}:{arg_sig}"


def _wrap(fn, namespace: str, ttl_seconds: int, adapter: TypeAdapter):
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        if not cache_active():
            _stats["bypassed"] += 1
            return await fn(self, *args, **kwargs)

        key = _build_key(namespace, fn.__name__, sig, self, args, kwargs)

        async def _read():
            raw = await cache_get(key)
            if raw is None:
                return False, None
            try:
                return True, adapter.validate_json(raw)
            except Exception:  # corrupt / outdated entry (e.g. schema changed)
                logger.warning("Discarding unreadable cache entry %s", key)
                await cache_delete(key)
                return False, None

        hit, value = await _read()                  # 1) fast path
        if hit:
            _stats["hits"] += 1
            return value

        async with _flight.hold(key):               # 2) only one request loads the DB
            hit, value = await _read()              #    someone may have filled it meanwhile
            if hit:
                _stats["hits"] += 1
                return value
            _stats["misses"] += 1
            result = await fn(self, *args, **kwargs)   # real database work
            try:
                payload = adapter.dump_json(result).decode()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Not caching %s (cannot serialise): %s", key, exc)
                return result
            await cache_set(key, payload, ttl_seconds)
            return result

    return wrapper


def apply_cache(cls: type, namespace: str, ttls: Dict[str, int],
                schema_module: Optional[str] = None) -> None:
    """
    Wrap the given async methods of ``cls`` with cache-aside caching.

    ``ttls`` maps method name -> seconds to keep the result.
    ``schema_module`` (optional) is a module path used to resolve return types
    written as quoted strings whose classes are imported lazily inside the
    method (AnalyticsService does this).

    A method whose return type cannot be resolved is left UNcached (with a
    warning) so importing the service never fails.
    """
    localns = vars(importlib.import_module(schema_module)) if schema_module else None
    for name, ttl in ttls.items():
        original = getattr(cls, name)  # AttributeError on a typo: fail loudly at import
        try:
            hint = typing.get_type_hints(original, localns=localns)["return"]
            adapter = TypeAdapter(hint)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cache skipped for %s.%s (cannot resolve return type: %s)",
                           cls.__name__, name, exc)
            continue
        setattr(cls, name, _wrap(original, namespace, ttl, adapter))