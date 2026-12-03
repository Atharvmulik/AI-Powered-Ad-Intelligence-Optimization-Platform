"""
Prometheus metrics for the Ad Intelligence Platform.

Two processes publish metrics and Prometheus scrapes both of them:

  API process     uvicorn app.main:app            ->  GET :8000/metrics
                  HTTP request timings (every route), host CPU and memory.

  Runner process  python -m app.synthetic.runner  ->  GET :8001/metrics
                  Model timings, total ad-decision time, DB write time,
                  rows written.

Design rules
------------
* Metrics only observe.  Nothing here changes a model input, a model output
  or a database write.  Any failure inside this module is logged and
  swallowed, so it can never break the pipeline or an API request.
* The base unit is seconds (Prometheus convention).  The UI converts to ms.
* `region` is a label on the pipeline metrics so a second deployment can be
  told apart later.  It is read from the REGION environment variable.
* Histogram buckets sit on the SLA lines from the PRD (30 ms inference,
  50 ms SHAP, 100 ms bid response) so "share of requests under the SLA"
  can be computed exactly, not interpolated.
"""

from __future__ import annotations

import functools
import logging
import os
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

from prometheus_client import REGISTRY, Counter, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily

if TYPE_CHECKING:  # pragma: no cover - typing only
    from fastapi import FastAPI

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


REGION: str = os.getenv("REGION", "local")
RUNNER_METRICS_PORT: int = _env_int("RUNNER_METRICS_PORT", 8001)

# Model calls: 5 ms .. 2.5 s.  30 ms, 50 ms and 100 ms are explicit bucket edges.
INFERENCE_BUCKETS = (0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5)
# Postgres batch writes (managed/cloud Postgres can take hundreds of ms).
DB_WRITE_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
# API requests.
API_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
# Event decided -> committed in Postgres: 100 ms .. 2 min. 3 s (the dashboard-lag SLA) is an edge.
PERSIST_DELAY_BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 30.0, 60.0, 120.0)

MODEL_CTR = "ctr"
MODEL_FRAUD = "fraud"
MODEL_RECOMMENDATION = "recommendation"
# One ad decision = these three calls, in this order, for the same event.
_DECISION_FIRST = MODEL_CTR
_DECISION_LAST = MODEL_RECOMMENDATION
_KNOWN_MODELS = (MODEL_CTR, MODEL_FRAUD, MODEL_RECOMMENDATION)


# ---------------------------------------------------------------------------
# Pipeline metric definitions (published by the runner process)
# ---------------------------------------------------------------------------

ML_INFERENCE_SECONDS = Histogram(
    "adai_ml_inference_seconds",
    "Wall-clock time of one model call (feature building + prediction). "
    "model = ctr | fraud | recommendation.",
    ["region", "model"],
    buckets=INFERENCE_BUCKETS,
)

AD_DECISION_SECONDS = Histogram(
    "adai_ad_decision_seconds",
    "Total time to decide one ad: CTR + fraud + recommendation for one event.",
    ["region"],
    buckets=INFERENCE_BUCKETS,
)

ML_INFERENCE_ERRORS = Counter(
    "adai_ml_inference_errors_total",
    "Model calls that returned no result (model missing or inference failed).",
    ["region", "model"],
)

EVENTS_PERSISTED = Counter(
    "adai_events_persisted_total",
    "Rows the runner wrote to Postgres. kind = click_events | "
    "recommendation_logs | ml_prediction_logs | fraud_events.",
    ["region", "kind"],
)

DB_BATCH_WRITE_SECONDS = Histogram(
    "adai_db_batch_write_seconds",
    "Time to persist one batch of events (inserts + commit).",
    ["region"],
    buckets=DB_WRITE_BUCKETS,
)

EVENT_TO_PERSIST_SECONDS = Histogram(
    "adai_event_to_persist_seconds",
    "Time from the start of an event's ad decision until its rows are committed to Postgres.",
    ["region"],
    buckets=PERSIST_DELAY_BUCKETS,
)


# ---------------------------------------------------------------------------
# Runner helpers
# ---------------------------------------------------------------------------

class _DecisionClock:
    """
    Adds up the three model calls that make one ad decision.

    The runner loop is single-threaded and calls ctr -> fraud -> recommendation
    back to back with no `await` between them, so one shared accumulator is
    safe.  If that loop ever becomes concurrent, switch this to a ContextVar.
    """

    def __init__(self) -> None:
        self.total_seconds = 0.0
        self.started_at = 0.0   # unix time the current event's CTR call began


_decision_clock = _DecisionClock()

# Start times of events whose decision succeeded and that are waiting to be
# written.  The runner writes events in the order they were decided, so the
# oldest entries belong to the next batch.
_pending_starts: "deque[float]" = deque(maxlen=100_000)


def _record_inference(model: str, elapsed: float, ok: bool) -> None:
    ML_INFERENCE_SECONDS.labels(region=REGION, model=model).observe(elapsed)
    if not ok:
        ML_INFERENCE_ERRORS.labels(region=REGION, model=model).inc()

    if model == _DECISION_FIRST:
        _decision_clock.total_seconds = elapsed          # new event: start over
        _decision_clock.started_at = time.time() - elapsed
    else:
        _decision_clock.total_seconds += elapsed

    # Only a fully successful decision counts as an ad decision.
    if model == _DECISION_LAST and ok:
        AD_DECISION_SECONDS.labels(region=REGION).observe(_decision_clock.total_seconds)
        _pending_starts.append(_decision_clock.started_at)


def instrument_inference(model: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """
    Wrap a synchronous model call so its duration is published.

    The wrapped function receives the same arguments and returns exactly what
    the original returns (including None).  Exceptions are re-raised unchanged.
    """
    if model not in _KNOWN_MODELS:
        raise ValueError(f"model must be one of {_KNOWN_MODELS}, got {model!r}")

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        result = None
        try:
            result = fn(*args, **kwargs)
            return result
        finally:
            elapsed = time.perf_counter() - start
            try:
                _record_inference(model, elapsed, ok=result is not None)
            except Exception:  # metrics must never break the pipeline
                log.debug("Could not record %s inference metric", model, exc_info=True)

    return wrapper


def instrument_writer(
    write_fn: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """
    Wrap SyntheticEventWriter.write so batch time, rows written and the delay
    from decision to commit are published.

    Returns whatever write() returns (a Counter of rows per table).
    """

    @functools.wraps(write_fn)
    async def wrapper(events: Any) -> Any:
        try:
            batch_size = len(events)
        except TypeError:
            batch_size = 0
        # Claim the start times of the events in this batch before awaiting the write.
        starts = [_pending_starts.popleft() for _ in range(min(batch_size, len(_pending_starts)))]

        start = time.perf_counter()
        totals = await write_fn(events)
        try:
            DB_BATCH_WRITE_SECONDS.labels(region=REGION).observe(time.perf_counter() - start)
            for kind, count in (totals or {}).items():
                if count:
                    EVENTS_PERSISTED.labels(region=REGION, kind=kind).inc(count)
            if totals and totals.get("ml_prediction_logs"):   # only when rows were really committed
                committed_at = time.time()
                for began in starts:
                    EVENT_TO_PERSIST_SECONDS.labels(region=REGION).observe(max(0.0, committed_at - began))
        except Exception:
            log.debug("Could not record DB write metrics", exc_info=True)
        return totals

    return wrapper


_runner_server_started = False


def start_runner_metrics_server(port: Optional[int] = None) -> bool:
    """
    Expose /metrics from the runner process (it is not a web server).

    Safe to call more than once.  If the port is taken (for example a second
    runner on the same machine) it logs a warning and the runner carries on
    without metrics.
    """
    global _runner_server_started
    if _runner_server_started:
        return True
    port = port or RUNNER_METRICS_PORT
    try:
        start_http_server(port)
    except OSError as exc:
        log.warning("Runner metrics server not started on port %s: %s", port, exc)
        return False
    _runner_server_started = True
    log.info("Runner metrics available at http://0.0.0.0:%s/metrics", port)
    return True


# ---------------------------------------------------------------------------
# Host CPU / memory (published by the API process)
# ---------------------------------------------------------------------------

class HostCollector:
    """
    Reads CPU and memory of the machine running the API at scrape time.

    adai_host_cpu_percent{core}    utilisation per core since the previous scrape
    adai_host_memory_bytes{type}   total | used | available | free, plus
                                   cached | buffers where the OS reports them
                                   (Linux does; Windows does not)

    In production on Linux, node_exporter is the standard replacement; only
    the queries in system_health_service.py would change.
    """

    def __init__(self) -> None:
        import psutil  # imported here so the module loads even if psutil is absent

        self._psutil = psutil
        psutil.cpu_percent(percpu=True)  # first call has no baseline; prime it

    def describe(self) -> list:
        # Returning [] stops the registry from calling collect() at registration,
        # which would consume the priming sample above.
        return []

    def collect(self):
        psutil = self._psutil

        cpu = GaugeMetricFamily(
            "adai_host_cpu_percent",
            "CPU utilisation per core since the previous scrape.",
            labels=["core"],
        )
        for index, percent in enumerate(psutil.cpu_percent(percpu=True)):
            cpu.add_metric([str(index)], float(percent))
        yield cpu

        memory = GaugeMetricFamily(
            "adai_host_memory_bytes",
            "Host memory in bytes by type.",
            labels=["type"],
        )
        snapshot = psutil.virtual_memory()
        for kind in ("total", "used", "available", "free", "cached", "buffers"):
            value = getattr(snapshot, kind, None)
            if value is not None:
                memory.add_metric([kind], float(value))
        yield memory


# ---------------------------------------------------------------------------
# API wiring
# ---------------------------------------------------------------------------

def install_metrics(app: "FastAPI") -> None:
    """
    Add request-timing middleware and GET /metrics to the FastAPI app.

    Call once inside create_app(), after the CORS middleware is added.
    The middleware only times HTTP requests; WebSocket connections pass
    through untouched.
    """
    from prometheus_fastapi_instrumentator import Instrumentator, metrics

    try:
        REGISTRY.register(HostCollector())
    except Exception as exc:  # psutil missing or already registered
        log.warning("Host CPU/memory metrics disabled: %s", exc)

    instrumentator = Instrumentator(
        should_group_status_codes=True,    # 2xx / 3xx / 4xx / 5xx
        should_ignore_untemplated=True,    # unknown paths do not create new series
        excluded_handlers=["/metrics"],
    )
    instrumentator.add(metrics.requests())
    instrumentator.add(metrics.latency(buckets=API_BUCKETS))
    instrumentator.instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
    log.info("Prometheus metrics enabled at /metrics")