"""
Minimal async client for the Prometheus HTTP API.

Used by SystemHealthService to read the metrics that metrics.py publishes.

* The address comes from the PROMETHEUS_URL environment variable
  (default http://localhost:9090, which is where docker-compose publishes it).
* Results are cached for a couple of seconds, so several browser tabs and
  WebSocket clients share one query instead of each hitting Prometheus.
* Every failure (unreachable, timeout, bad response) raises
  PrometheusUnavailable.  Callers decide what to show; nothing here
  invents a value.
"""

from __future__ import annotations

import logging
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

log = logging.getLogger(__name__)

PROMETHEUS_URL: str = os.getenv("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")

_TIMEOUT_SECONDS = 3.0
_INSTANT_TTL_SECONDS = 2.0     # live panels refresh every few seconds
_RANGE_TTL_SECONDS = 30.0      # hourly history changes slowly

# (labels, value) for an instant query
Sample = Tuple[Dict[str, str], float]
# (labels, [(unix_timestamp, value), ...]) for a range query
Series = Tuple[Dict[str, str], List[Tuple[float, float]]]


class PrometheusUnavailable(RuntimeError):
    """Prometheus could not be reached or returned an unusable response."""


_client: Optional[httpx.AsyncClient] = None
_cache: Dict[Tuple[Any, ...], Tuple[float, Any]] = {}


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(base_url=PROMETHEUS_URL, timeout=_TIMEOUT_SECONDS)
    return _client


def _cached(key: Tuple[Any, ...], ttl: float) -> Optional[Any]:
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    return None


def _finite(raw: Any) -> Optional[float]:
    """Prometheus returns numbers as strings, including "NaN" and "+Inf"."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


async def _get(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    try:
        response = await _get_client().get(path, params=params)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PrometheusUnavailable(f"{PROMETHEUS_URL}: {exc}") from exc
    if payload.get("status") != "success":
        raise PrometheusUnavailable(f"query failed: {payload.get('error', 'unknown error')}")
    return payload["data"]


async def query(expr: str) -> List[Sample]:
    """Run an instant query. Samples whose value is NaN or infinite are dropped."""
    key = ("instant", expr)
    cached = _cached(key, _INSTANT_TTL_SECONDS)
    if cached is not None:
        return cached

    data = await _get("/api/v1/query", {"query": expr})
    samples: List[Sample] = []
    for item in data.get("result", []):
        value = _finite(item["value"][1])
        if value is not None:
            samples.append((item["metric"], value))

    _cache[key] = (time.monotonic(), samples)
    return samples


async def query_range(expr: str, start: float, end: float, step: float) -> List[Series]:
    """Run a range query. Points whose value is NaN or infinite are dropped."""
    key = ("range", expr, int(start // step), int(end // step), step)
    cached = _cached(key, _RANGE_TTL_SECONDS)
    if cached is not None:
        return cached

    data = await _get(
        "/api/v1/query_range",
        {"query": expr, "start": start, "end": end, "step": step},
    )
    series: List[Series] = []
    for item in data.get("result", []):
        points = [
            (float(ts), value)
            for ts, raw in item["values"]
            if (value := _finite(raw)) is not None
        ]
        if points:
            series.append((item["metric"], points))

    _cache[key] = (time.monotonic(), series)
    return series


def first_value(samples: List[Sample]) -> Optional[float]:
    """Value of the first sample, or None when the query returned nothing."""
    return samples[0][1] if samples else None