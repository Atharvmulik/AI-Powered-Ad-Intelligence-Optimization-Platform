"""
SystemHealthService — real infrastructure health for the System Health page.

Data sources
------------
Prometheus (app.core.prometheus_api)
    Service timings, SLA badges, latency trend, event throughput, host CPU
    and memory.  The metrics are published by app/core/metrics.py.
Postgres (AsyncSession)
    A live round-trip probe, the fraud-alert count, and the audit-log lines
    (built from rows that already exist in fraud_events / ml_prediction_logs).

Nothing in this file is generated or simulated.  A value that cannot be
measured is reported as 0 with the status "Unknown" / "UNKNOWN", never as a
made-up healthy number.  If Prometheus is unreachable the service still
answers; everything that comes from Prometheus is reported as unknown.

The public interface (class name, method names, signatures, return types) is
unchanged, so the router and the WebSocket module need no edits.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from sqlalchemy import desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core import prometheus_api as prom
from app.core.prometheus_api import PrometheusUnavailable, Sample
from app.schemas.system_health import (
    AuditLogEntry,
    KafkaThroughputResponse,
    LatencyTrendResponse,
    NFRBadgeResponse,
    ServiceHealthResponse,
    SystemLiveUpdate,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Targets and thresholds (PRD Section 6 and 13)
# ---------------------------------------------------------------------------

_ML_TARGET_MS: float = 30.0          # ML inference < 30 ms
_BID_TARGET_MS: float = 100.0        # ad selection + fraud check < 100 ms
_LAG_TARGET_S: float = 3.0           # event to dashboard < 3 s
_EVENTS_TARGET_EPS: float = 10_000.0 # event pipeline dev throughput

# A value above its target but within this multiple is a WARNING; beyond it, a BREACH.
_WARNING_MULTIPLIER: float = 2.0

# Card status thresholds
_API_DEGRADED_S: float = 1.0         # API P99 above this -> Degraded
_DB_DEGRADED_S: float = 0.5          # Postgres round trip above this -> Degraded
_MODEL_DOWN_SUCCESS_RATIO: float = 0.5   # fewer successful calls than this -> Down

# Latency trend
_TREND_HOURS: int = 12
_TREND_STEP_SECONDS: int = 3600
_TREND_WINDOW: str = "1h"

# Audit log
_AUDIT_SCAN_ROWS: int = 500          # newest prediction rows inspected for slow ones
_SLOW_PREDICTION_MS: float = 300.0   # "slow" is far above normal, so the panel is not flooded

_GIB: float = 1024.0 ** 3            # memory is reported in GiB, like Task Manager


# ---------------------------------------------------------------------------
# PromQL
# ---------------------------------------------------------------------------

def _p99(metric: str, selector: str = "") -> str:
    return f"histogram_quantile(0.99, sum by (le) (rate({metric}_bucket{selector}[5m])))"


def _success_ratio(model: str) -> str:
    """Share of model calls (last 24 h) that returned a result."""
    errors = f'sum(increase(adai_ml_inference_errors_total{{model="{model}"}}[24h])) or vector(0)'
    calls = f'sum(increase(adai_ml_inference_seconds_count{{model="{model}"}}[24h]))'
    return f"1 - (({errors}) / {calls})"


_Q_CTR_P99 = _p99("adai_ml_inference_seconds", '{model="ctr"}')
_Q_FRAUD_P99 = _p99("adai_ml_inference_seconds", '{model="fraud"}')
_Q_RECO_P99 = _p99("adai_ml_inference_seconds", '{model="recommendation"}')
_Q_DECISION_P99 = _p99("adai_ad_decision_seconds")
_Q_PERSIST_P99 = _p99("adai_event_to_persist_seconds")
_Q_API_P99 = _p99("http_request_duration_seconds", '{job="adai-api"}')
_Q_API_SCRAPE = 'scrape_duration_seconds{job="adai-api"}'
_Q_API_UP = 'up{job="adai-api"}'
_Q_API_AVAIL = 'avg_over_time(up{job="adai-api"}[24h])'
_Q_RUNNER_UP = 'up{job="adai-runner"}'
_Q_RUNNER_AVAIL = 'avg_over_time(up{job="adai-runner"}[24h])'
_Q_EVENTS_RATE = 'sum(rate(adai_events_persisted_total{kind="ml_prediction_logs"}[1m]))'
_Q_CPU = "adai_host_cpu_percent"
_Q_MEMORY = "adai_host_memory_bytes"
_Q_TREND = (
    "histogram_quantile(0.99, sum by (le, region) "
    f"(increase(adai_ad_decision_seconds_bucket[{_TREND_WINDOW}])))"
)


# ---------------------------------------------------------------------------
# Lazy model import — avoids circular imports, same pattern as the other services
# ---------------------------------------------------------------------------

def _models():
    from app.db.models import FraudEvent, MLPredictionLog  # noqa: PLC0415
    return FraudEvent, MLPredictionLog


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_last_warning_at: float = 0.0


def _warn_unavailable(exc: Exception) -> None:
    """Log at most once every 30 s; the WebSocket asks every few seconds."""
    global _last_warning_at
    now = time.monotonic()
    if now - _last_warning_at >= 30.0:
        _last_warning_at = now
        logger.warning("Prometheus unavailable, reporting unknown: %s", exc)


class _Prom:
    """Runs PromQL for one request and remembers whether Prometheus answered."""

    def __init__(self) -> None:
        self.unavailable = False

    async def scalar(self, expr: str) -> Optional[float]:
        samples = await self.vector(expr)
        return prom.first_value(samples)

    async def vector(self, expr: str) -> List[Sample]:
        try:
            return await prom.query(expr)
        except PrometheusUnavailable as exc:
            self.unavailable = True
            _warn_unavailable(exc)
            return []


def _ms(seconds: Optional[float]) -> Optional[float]:
    return None if seconds is None else seconds * 1000.0


def _sla_status(value: Optional[float], target: float) -> str:
    """OK within target, WARNING up to 2x target, BREACH beyond, UNKNOWN if not measured."""
    if value is None:
        return "UNKNOWN"
    if value <= target:
        return "OK"
    if value <= target * _WARNING_MULTIPLIER:
        return "WARNING"
    return "BREACH"


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _card(
    name: str,
    status: str,
    uptime: Optional[float],
    latency_ms: Optional[float],
    now: datetime,
) -> ServiceHealthResponse:
    uptime_pct = 0.0 if uptime is None else max(0.0, min(100.0, uptime * 100.0))
    return ServiceHealthResponse(
        service_name=name,
        status=status,
        uptime=round(uptime_pct, 3),
        latency_ms=round(latency_ms or 0.0, 2),
        last_heartbeat=now,
    )


def _model_status(
    p99_ms: Optional[float],
    success: Optional[float],
    runner_up: Optional[float],
) -> str:
    if p99_ms is None:
        return "Down" if runner_up is not None and runner_up < 1 else "Unknown"
    if success is not None and success < _MODEL_DOWN_SUCCESS_RATIO:
        return "Down"
    return "Healthy" if p99_ms <= _ML_TARGET_MS else "Degraded"


# ---------------------------------------------------------------------------
# SystemHealthService
# ---------------------------------------------------------------------------

class SystemHealthService:
    """
    Encapsulates all infrastructure-health reads for the System Health module.

    Parameters
    ----------
    db : AsyncSession
        Injected async SQLAlchemy session.
    """

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # Postgres probe
    # ------------------------------------------------------------------

    async def _probe_database(self) -> Optional[float]:
        """Round-trip time of SELECT 1 in seconds, or None if the query failed."""
        started = time.perf_counter()
        try:
            await self._db.execute(text("SELECT 1"))
        except Exception:
            logger.exception("PostgreSQL probe failed")
            return None
        return time.perf_counter() - started

    # ------------------------------------------------------------------
    # 1. Service Health Cards
    # ------------------------------------------------------------------

    async def get_service_cards(self) -> List[ServiceHealthResponse]:
        """
        One card per component that is actually deployed, sorted by name.

        Core API          availability and P99 of the API (Prometheus)
        Event Pipeline    the runner process: up/down, throughput, decision P99
        ML Inference      CTR model: P99 and call success rate
        Fraud Detection   fraud model: P99 and call success rate
        Recommendation Engine   recommender: P99 and call success rate
        PostgreSQL        live SELECT 1 round trip from this API

        Kafka and Redis are not deployed, so they have no card.  When they are
        added and expose metrics, add their entries here.
        """
        p = _Prom()
        now = datetime.now(timezone.utc)

        (
            api_up, api_avail, api_p99, api_scrape,
            runner_up, runner_avail, events_rate, decision_p99,
            ctr_p99, fraud_p99, reco_p99,
            ctr_ok, fraud_ok, reco_ok,
            db_seconds,
        ) = await asyncio.gather(
            p.scalar(_Q_API_UP), p.scalar(_Q_API_AVAIL),
            p.scalar(_Q_API_P99), p.scalar(_Q_API_SCRAPE),
            p.scalar(_Q_RUNNER_UP), p.scalar(_Q_RUNNER_AVAIL),
            p.scalar(_Q_EVENTS_RATE), p.scalar(_Q_DECISION_P99),
            p.scalar(_Q_CTR_P99), p.scalar(_Q_FRAUD_P99), p.scalar(_Q_RECO_P99),
            p.scalar(_success_ratio("ctr")),
            p.scalar(_success_ratio("fraud")),
            p.scalar(_success_ratio("recommendation")),
            self._probe_database(),
        )

        # Core API: real request P99, or Prometheus's own scrape time when idle.
        api_latency_s = api_p99 if api_p99 is not None else api_scrape
        if api_up is None:
            api_status = "Unknown"
        elif api_up < 1:
            api_status = "Down"
        else:
            api_status = "Degraded" if (api_latency_s or 0.0) > _API_DEGRADED_S else "Healthy"

        # Event pipeline: the runner stands in for the live ad-serving path.
        if runner_up is None:
            pipeline_status = "Unknown"
        elif runner_up < 1:
            pipeline_status = "Down"
        elif not events_rate or events_rate <= 0:
            pipeline_status = "Degraded"   # process is up but nothing is being persisted
        else:
            pipeline_status = "Healthy"

        # PostgreSQL: a failed probe is Down; a slow one is Degraded.
        if db_seconds is None:
            db_status = "Down"
        else:
            db_status = "Degraded" if db_seconds > _DB_DEGRADED_S else "Healthy"

        cards = [
            _card("Core API", api_status, api_avail, _ms(api_latency_s), now),
            _card("Event Pipeline", pipeline_status, runner_avail, _ms(decision_p99), now),
            _card("ML Inference", _model_status(_ms(ctr_p99), ctr_ok, runner_up), ctr_ok, _ms(ctr_p99), now),
            _card("Fraud Detection", _model_status(_ms(fraud_p99), fraud_ok, runner_up), fraud_ok, _ms(fraud_p99), now),
            _card("Recommendation Engine", _model_status(_ms(reco_p99), reco_ok, runner_up), reco_ok, _ms(reco_p99), now),
            # Uptime for PostgreSQL is the result of this one probe (no history yet).
            _card("PostgreSQL", db_status, 0.0 if db_seconds is None else 1.0, _ms(db_seconds), now),
        ]
        return sorted(cards, key=lambda c: c.service_name)

    # ------------------------------------------------------------------
    # 2. NFR Badges
    # ------------------------------------------------------------------

    async def get_nfr_badges(self) -> NFRBadgeResponse:
        """
        The three SLA pills, each a P99 over the last 5 minutes.

        bid_engine_sla   P99 of one full ad decision (CTR + fraud + recommendation), ms
        ml_sla           P99 of the CTR model call, ms
        dashboard_sla    P99 of the time from an event's decision to its commit
                         in Postgres, seconds.  This is the write side of the
                         dashboard lag; the WebSocket push interval is added
                         on top of it.
        """
        p = _Prom()
        bid_s, ml_s, lag_s = await asyncio.gather(
            p.scalar(_Q_DECISION_P99), p.scalar(_Q_CTR_P99), p.scalar(_Q_PERSIST_P99),
        )
        bid_ms, ml_ms = _ms(bid_s), _ms(ml_s)

        return NFRBadgeResponse(
            bid_engine_sla=round(bid_ms or 0.0, 1),
            ml_sla=round(ml_ms or 0.0, 1),
            dashboard_sla=round(lag_s or 0.0, 2),
            bid_engine_status=_sla_status(bid_ms, _BID_TARGET_MS),
            ml_status=_sla_status(ml_ms, _ML_TARGET_MS),
            dashboard_status=_sla_status(lag_s, _LAG_TARGET_S),
        )

    # ------------------------------------------------------------------
    # 3. Global Latency Trend (P99)
    # ------------------------------------------------------------------

    async def get_latency_trend(self) -> List[LatencyTrendResponse]:
        """
        Hourly P99 of the ad-decision time over the last 12 hours, one entry
        per region label.  Timestamps are UTC "HH:MM".

        History exists only from the moment Prometheus started scraping, so the
        series is short at first.  With no data the list is empty.
        """
        end = time.time()
        start = end - _TREND_HOURS * 3600
        try:
            series = await prom.query_range(_Q_TREND, start, end, _TREND_STEP_SECONDS)
        except PrometheusUnavailable as exc:
            _warn_unavailable(exc)
            return []

        trend: List[LatencyTrendResponse] = []
        for labels, points in sorted(series, key=lambda s: s[0].get("region", "")):
            trend.append(
                LatencyTrendResponse(
                    region=labels.get("region", "unknown"),
                    timestamps=[
                        datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M")
                        for ts, _ in points
                    ],
                    latency_p99_ms=[round(value * 1000.0, 2) for _, value in points],
                )
            )
        return trend

    # ------------------------------------------------------------------
    # 4. Event throughput  (route is still /kafka-throughput)
    # ------------------------------------------------------------------

    async def get_kafka_throughput(self) -> KafkaThroughputResponse:
        """
        Events per second persisted by the pipeline, against the 10,000/s dev
        target.  Kafka is not deployed yet, so this counts rows the runner
        commits to ml_prediction_logs.
        """
        eps = await _Prom().scalar(_Q_EVENTS_RATE) or 0.0
        return KafkaThroughputResponse(
            events_per_second=round(eps, 2),
            target=_EVENTS_TARGET_EPS,
            above_target=eps >= _EVENTS_TARGET_EPS,
        )

    # ------------------------------------------------------------------
    # 5. Live Audit Log  (Option A: built from existing tables)
    # ------------------------------------------------------------------

    async def get_audit_log(self, limit: int = 50) -> List[AuditLogEntry]:
        """
        Newest-first audit lines built from rows that already exist:

        fraud_events        every flagged event, level from its severity
        ml_prediction_logs  only unusually slow predictions

        When a dedicated audit_logs table is added, replace the body of this
        method; the signature and the AuditLogEntry schema stay the same.

        The synthetic generator stamps events up to a session length ahead of
        the moment they are written, so each timestamp is capped at "now".
        """
        FraudEvent, MLPredictionLog = _models()
        db = self._db
        now = datetime.now(timezone.utc)
        entries: List[AuditLogEntry] = []

        fraud_rows = (
            await db.execute(select(FraudEvent).order_by(desc(FraudEvent.event_id)).limit(limit))
        ).scalars().all()
        for row in fraud_rows:
            severity = (row.severity or "").upper()
            level = "ERROR" if severity == "CRITICAL" else "WARN" if severity == "HIGH" else "INFO"
            entries.append(
                AuditLogEntry(
                    timestamp=min(_aware(row.timestamp), now),
                    service_name="Fraud Detection",
                    level=level,
                    message=(
                        f"Fraud flagged: {row.fraud_category} from {row.ip_address} "
                        f"(score {row.fraud_score:.2f}, {row.status})"
                    ),
                )
            )

        # Look only at the newest rows (primary-key order) so this stays cheap on a big table.
        newest = select(MLPredictionLog).order_by(desc(MLPredictionLog.prediction_id)).limit(_AUDIT_SCAN_ROWS).subquery()
        recent = aliased(MLPredictionLog, newest)
        slow_rows = (
            await db.execute(
                select(recent)
                .where(recent.inference_latency_ms >= _SLOW_PREDICTION_MS)
                .order_by(desc(recent.prediction_id))
                .limit(limit)
            )
        ).scalars().all()
        for row in slow_rows:
            entries.append(
                AuditLogEntry(
                    timestamp=min(_aware(row.timestamp), now),
                    service_name="ML Inference",
                    level="WARN",
                    message=(
                        f"Slow prediction for event {row.event_id or row.prediction_id}: "
                        f"{row.inference_latency_ms:.0f} ms (target {_ML_TARGET_MS:.0f} ms)"
                    ),
                )
            )

        entries.sort(key=lambda e: e.timestamp, reverse=True)
        return entries[:limit]

    # ------------------------------------------------------------------
    # 6. Live Snapshot  (used by the WebSocket push loop)
    # ------------------------------------------------------------------

    async def get_live_snapshot(self) -> SystemLiveUpdate:
        """
        Snapshot pushed to every connected dashboard every few seconds.

        Every Prometheus query is cached for 2 s, so the cost does not grow
        with the number of connected clients.
        """
        FraudEvent, _ = _models()
        p = _Prom()
        now = datetime.now(timezone.utc)

        async def pending_alerts() -> int:
            since = datetime.fromtimestamp(time.time() - 15 * 60, tz=timezone.utc)
            result = await self._db.execute(
                select(func.count())
                .select_from(FraudEvent)
                .where(FraudEvent.timestamp >= since)
                .where(FraudEvent.status == "Pending")
            )
            return result.scalar_one() or 0

        eps, ctr_p99, cpu, memory, alerts = await asyncio.gather(
            p.scalar(_Q_EVENTS_RATE),
            p.scalar(_Q_CTR_P99),
            p.vector(_Q_CPU),
            p.vector(_Q_MEMORY),
            pending_alerts(),
        )

        cores: List[float] = [
            round(value, 1)
            for labels, value in sorted(cpu, key=lambda s: int(s[0].get("core", 0)))
        ]
        by_type: Dict[str, float] = {labels.get("type", ""): value for labels, value in memory}

        def gib(kind: str) -> Optional[float]:
            return round(by_type[kind] / _GIB, 2) if kind in by_type else None

        return SystemLiveUpdate(
            events_per_second=round(eps or 0.0, 2),
            active_alerts=alerts,
            ml_latency=round(_ms(ctr_p99) or 0.0, 1),
            cpu_percent=round(sum(cores) / len(cores), 1) if cores else None,
            cpu_cores=cores,
            memory_total_gb=gib("total"),
            memory_used_gb=gib("used"),
            memory_available_gb=gib("available"),
            memory_cached_gb=gib("cached"),
            metrics_available=not p.unavailable,
            timestamp=now,
        )