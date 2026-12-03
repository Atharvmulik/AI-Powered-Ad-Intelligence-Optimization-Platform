"""
RealtimeEventsService — service layer for the Real-Time Events module.

Revision note
-------------
Fraud tracking and service-health badges no longer use dedicated tables.
Fraud counting reads RealtimeEventLog directly (event_type == "FRAUD"),
bounded by StreamControlState.fraud_counter_reset_at for a non-destructive
"Reset" action. Service-health badges read the latest InfrastructureMetric
row per service_name instead of a separate ServiceHealthStatus table,
since InfrastructureMetric is a heartbeat time-series shared with the
System Health module.

Architecture notes
------------------
* Async SQLAlchemy sessions are used throughout (AsyncSession).
* Every public method is an async coroutine.
* _models() lazily imports ORM classes and returns a SimpleNamespace
  (attribute access), never a positional tuple.
* Redis-ready / Kafka-ready stubs are present and clearly marked.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional, Tuple

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.realtime_events import (
    ClusterNodeItem,
    EventDistributionResponse,
    EventLogItemResponse,
    EventLogListResponse,
    EventLogSearchResponse,
    ExportResponse,
    FraudResetResponse,
    LatencyPoint,
    LatencySeriesResponse,
    MetricsSummaryResponse,
    MetricsTickPayload,
    NodesActiveResponse,
    RealtimeEventsLiveSnapshot,
    ServiceHealthItem,
    StreamControlResponse,
    StreamStatusResponse,
    SystemPatchResponse,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module constants
# ---------------------------------------------------------------------------

TOTAL_EVENTS_TARGET: int = 100_000_000
HIGH_LATENCY_THRESHOLD_MS: float = 8.0
STREAM_CONTROL_SINGLETON_ID: int = 1
DEFAULT_LOG_LIMIT: int = 50
DEFAULT_EXPORT_LIMIT: int = 1_000

# The four infrastructure services this screen's status badges track.
# get_status() fetches the latest InfrastructureMetric heartbeat row for
# each of these — shared table with the System Health module.
TARGET_SERVICE_NAMES: Tuple[str, ...] = ("kafka", "ml_pipeline", "fraud_engine", "redis_cache")


# ---------------------------------------------------------------------------
# Lazy model imports — SimpleNamespace (attribute access), never a
# positional tuple, so call sites are immune to import-order changes.
# ---------------------------------------------------------------------------

def _models() -> SimpleNamespace:
    """Return ORM model classes at call time to avoid circular imports."""
    from app.db.models import (  # noqa: PLC0415
        ClusterNode,
        InfrastructureMetric,
        RealtimeEventLog,
        StreamControlState,
        StreamMetricSnapshot,
        SystemPatchInfo,
    )
    return SimpleNamespace(
        ClusterNode=ClusterNode,
        InfrastructureMetric=InfrastructureMetric,
        RealtimeEventLog=RealtimeEventLog,
        StreamControlState=StreamControlState,
        StreamMetricSnapshot=StreamMetricSnapshot,
        SystemPatchInfo=SystemPatchInfo,
    )


# ---------------------------------------------------------------------------
# Cache helper stub  (Redis-ready)
# ---------------------------------------------------------------------------

async def _cache_get(key: str) -> Optional[str]:
    """
    Redis GET stub.

    Replace with:
        value = await redis_client.get(key)
        return value.decode() if value else None
    """
    return None  # pragma: no cover


async def _cache_set(key: str, value: str, ttl_seconds: int = 30) -> None:
    """
    Redis SET stub.

    Replace with:
        await redis_client.setex(key, ttl_seconds, value)
    """
    return  # pragma: no cover


# ---------------------------------------------------------------------------
# Kafka helper stub  (Kafka-ready)
# ---------------------------------------------------------------------------

async def _publish_event(topic: str, payload: dict) -> None:
    """
    AIOKafka producer stub.

    Replace with:
        await kafka_producer.send_and_wait(topic, value=json.dumps(payload).encode())
    """
    return  # pragma: no cover


# ---------------------------------------------------------------------------
# RealtimeEventsService
# ---------------------------------------------------------------------------

class RealtimeEventsService:
    """
    Encapsulates all queries and mutations for the Real-Time Events module.

    Parameters
    ----------
    db : AsyncSession
        Injected async SQLAlchemy session.
    """

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_log_item(row) -> EventLogItemResponse:
        """Map a RealtimeEventLog ORM row to its response schema."""
        return EventLogItemResponse(
            id=row.id,
            event_type=row.event_type,
            campaign_id=row.campaign_id,
            ip_address=row.ip_address,
            score=row.score,
            line_text=row.line_text,
            payload=row.payload,
            created_at=row.created_at,
        )

    async def _get_or_create_control_state(self):
        """Fetch the singleton StreamControlState row, creating it if absent."""
        m = _models()
        db = self._db

        result = await db.execute(
            select(m.StreamControlState).where(m.StreamControlState.id == STREAM_CONTROL_SINGLETON_ID)
        )
        state = result.scalar_one_or_none()

        if state is None:
            state = m.StreamControlState(id=STREAM_CONTROL_SINGLETON_ID, is_paused=False)
            db.add(state)
            await db.commit()
            await db.refresh(state)

        return state

    async def _fraud_count_since(self, since: datetime) -> int:
        """Count FRAUD-type event logs created at or after `since`."""
        m = _models()
        result = await self._db.execute(
            select(func.count())
            .select_from(m.RealtimeEventLog)
            .where(
                m.RealtimeEventLog.event_type == "FRAUD",
                m.RealtimeEventLog.created_at >= since,
            )
        )
        return result.scalar_one() or 0

    # ------------------------------------------------------------------
    # 1. Summary Metrics
    # ------------------------------------------------------------------

    async def get_summary_metrics(self) -> MetricsSummaryResponse:
        """
        Compute the top stat cards: Events/Second, Total Events (Today),
        Kafka Latency, Fraud Blocked.

        Returns
        -------
        MetricsSummaryResponse
        """
        m = _models()
        db = self._db
        now = datetime.now(timezone.utc)
        start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)

        latest_result = await db.execute(
            select(m.StreamMetricSnapshot).order_by(desc(m.StreamMetricSnapshot.captured_at)).limit(2)
        )
        snapshots = latest_result.scalars().all()

        latest = snapshots[0] if snapshots else None
        previous = snapshots[1] if len(snapshots) > 1 else None

        events_per_second: float = float(latest.events_per_second) if latest else 0.0
        kafka_latency_ms: float = float(latest.kafka_latency_ms) if latest else 0.0

        delta_pct: float = 0.0
        if latest and previous and previous.events_per_second > 0:
            delta_pct = round(
                ((latest.events_per_second - previous.events_per_second) / previous.events_per_second) * 100,
                2,
            )

        total_today_result = await db.execute(
            select(func.count())
            .select_from(m.RealtimeEventLog)
            .where(m.RealtimeEventLog.created_at >= start_of_day)
        )
        total_events_today: int = total_today_result.scalar_one() or (
            latest.total_events_today if latest else 0
        )

        # fraud blocked today — bounded by both "today" and the last reset
        control_state = await self._get_or_create_control_state()
        reset_at = control_state.fraud_counter_reset_at
        fraud_boundary = max(start_of_day, reset_at) if reset_at else start_of_day
        fraud_blocked_today = await self._fraud_count_since(fraud_boundary)

        kafka_latency_status = "high_load" if kafka_latency_ms > HIGH_LATENCY_THRESHOLD_MS else "normal"

        return MetricsSummaryResponse(
            events_per_second=events_per_second,
            events_per_second_delta_pct=delta_pct,
            total_events_today=total_events_today,
            total_events_target=TOTAL_EVENTS_TARGET,
            kafka_latency_ms=kafka_latency_ms,
            kafka_latency_status=kafka_latency_status,
            fraud_blocked_today=fraud_blocked_today,
        )

    # ------------------------------------------------------------------
    # 2. Event Distribution
    # ------------------------------------------------------------------

    async def get_distribution(self) -> EventDistributionResponse:
        """
        Aggregate today's event counts by type for the Event Distribution panel.

        Returns
        -------
        EventDistributionResponse
        """
        m = _models()
        db = self._db
        now = datetime.now(timezone.utc)
        start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)

        result = await db.execute(
            select(m.RealtimeEventLog.event_type, func.count().label("cnt"))
            .where(m.RealtimeEventLog.created_at >= start_of_day)
            .group_by(m.RealtimeEventLog.event_type)
        )
        counts = {row.event_type: row.cnt for row in result.all()}

        return EventDistributionResponse(
            clicks_count=counts.get("CLICK", 0),
            fraud_count=counts.get("FRAUD", 0),
            preds_count=counts.get("PRED", 0),
            shap_count=counts.get("SHAP", 0),
            captured_at=now,
        )

    # ------------------------------------------------------------------
    # 3. Latency Chart
    # ------------------------------------------------------------------

    async def get_latency_chart(self, window_seconds: int = 60) -> LatencySeriesResponse:
        """
        Return kafka_latency_ms points from StreamMetricSnapshot within the
        requested trailing window, for the Latencies (60s) sparkline.

        Parameters
        ----------
        window_seconds : int

        Returns
        -------
        LatencySeriesResponse
        """
        m = _models()
        db = self._db
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(seconds=window_seconds)

        result = await db.execute(
            select(m.StreamMetricSnapshot)
            .where(m.StreamMetricSnapshot.captured_at >= window_start)
            .order_by(m.StreamMetricSnapshot.captured_at.asc())
        )
        snapshots = result.scalars().all()

        points = [
            LatencyPoint(timestamp=s.captured_at, latency_ms=float(s.kafka_latency_ms))
            for s in snapshots
        ]

        return LatencySeriesResponse(window=f"{window_seconds}s", points=points)

    # ------------------------------------------------------------------
    # 4. Nodes Active
    # ------------------------------------------------------------------

    async def get_nodes(self) -> NodesActiveResponse:
        """
        Return cluster node health for the "Nodes Active" card.

        Returns
        -------
        NodesActiveResponse
        """
        m = _models()
        db = self._db

        result = await db.execute(select(m.ClusterNode).order_by(m.ClusterNode.node_name.asc()))
        nodes = result.scalars().all()

        healthy_nodes = sum(1 for n in nodes if n.is_healthy)
        total_nodes = len(nodes)
        region = nodes[0].region if nodes else "US-EAST-1"

        node_items = [
            ClusterNodeItem(
                node_name=n.node_name,
                region=n.region,
                is_healthy=n.is_healthy,
                last_heartbeat=n.last_heartbeat,
            )
            for n in nodes
        ]

        return NodesActiveResponse(
            healthy_nodes=healthy_nodes,
            total_nodes=total_nodes,
            region=region,
            nodes=node_items,
        )

    # ------------------------------------------------------------------
    # 5. Latest AI Patch
    # ------------------------------------------------------------------

    async def get_patch_info(self) -> SystemPatchResponse:
        """
        Return the most recently deployed patch for the "Latest AI Patch" card.

        Returns
        -------
        SystemPatchResponse
        """
        m = _models()
        db = self._db

        result = await db.execute(
            select(m.SystemPatchInfo).order_by(desc(m.SystemPatchInfo.deployed_at)).limit(1)
        )
        patch = result.scalar_one_or_none()

        if patch is None:
            return SystemPatchResponse(
                version="V-1.0.0",
                description="Initial deployment",
                deployed_at=datetime.now(timezone.utc),
            )

        return SystemPatchResponse(
            version=patch.version,
            description=patch.description,
            deployed_at=patch.deployed_at,
        )

    # ------------------------------------------------------------------
    # 6. Service Status Badges
    # ------------------------------------------------------------------

    async def get_status(self) -> StreamStatusResponse:
        """
        Return status for Kafka / ML Pipeline / Fraud Engine / Redis Cache
        badges, reading the latest InfrastructureMetric heartbeat row per
        service name (shared table with the System Health module).

        Returns
        -------
        StreamStatusResponse
        """
        m = _models()
        db = self._db

        services: list[ServiceHealthItem] = []
        for name in TARGET_SERVICE_NAMES:
            result = await db.execute(
                select(m.InfrastructureMetric)
                .where(m.InfrastructureMetric.service_name == name)
                .order_by(desc(m.InfrastructureMetric.heartbeat_timestamp))
                .limit(1)
            )
            row = result.scalar_one_or_none()
            if row is not None:
                services.append(
                    ServiceHealthItem(
                        service_name=row.service_name,
                        status=row.status,
                        detail=row.detail,
                        updated_at=row.heartbeat_timestamp,
                    )
                )

        return StreamStatusResponse(services=services)

    # ------------------------------------------------------------------
    # 7. Event Log (console pane, cursor-paginated)
    # ------------------------------------------------------------------

    async def get_logs(
        self,
        limit: int = DEFAULT_LOG_LIMIT,
        before: Optional[int] = None,
    ) -> EventLogListResponse:
        """
        Cursor-paginated backfill of the live console pane, newest first.

        Parameters
        ----------
        limit : int
        before : Optional[int]
            Fetch rows with id < before (older than this cursor).

        Returns
        -------
        EventLogListResponse
        """
        m = _models()
        db = self._db

        query = select(m.RealtimeEventLog).order_by(desc(m.RealtimeEventLog.id))
        if before is not None:
            query = query.where(m.RealtimeEventLog.id < before)

        query = query.limit(limit + 1)

        result = await db.execute(query)
        rows = result.scalars().all()

        has_more = len(rows) > limit
        page_rows = rows[:limit]

        items = [self._row_to_log_item(r) for r in page_rows]
        next_cursor = page_rows[-1].id if has_more and page_rows else None

        return EventLogListResponse(items=items, next_cursor=next_cursor, has_more=has_more)

    # ------------------------------------------------------------------
    # 8. Search
    # ------------------------------------------------------------------

    async def search_logs(self, query: str, limit: int = DEFAULT_LOG_LIMIT) -> EventLogSearchResponse:
        """
        Search event logs by campaign ID, IP address, or console line text.

        Parameters
        ----------
        query : str
        limit : int

        Returns
        -------
        EventLogSearchResponse
        """
        m = _models()
        db = self._db

        like_pattern = f"%{query}%"
        filter_clause = or_(
            m.RealtimeEventLog.campaign_id.ilike(like_pattern),
            m.RealtimeEventLog.ip_address.ilike(like_pattern),
            m.RealtimeEventLog.line_text.ilike(like_pattern),
        )

        count_result = await db.execute(
            select(func.count()).select_from(m.RealtimeEventLog).where(filter_clause)
        )
        total_matches: int = count_result.scalar_one() or 0

        result = await db.execute(
            select(m.RealtimeEventLog)
            .where(filter_clause)
            .order_by(desc(m.RealtimeEventLog.id))
            .limit(limit)
        )
        rows = result.scalars().all()

        return EventLogSearchResponse(
            query=query,
            results=[self._row_to_log_item(r) for r in rows],
            total_matches=total_matches,
        )

    # ------------------------------------------------------------------
    # 9. Export — JSON
    # ------------------------------------------------------------------

    async def export_json(self, limit: int = DEFAULT_EXPORT_LIMIT) -> Tuple[str, ExportResponse]:
        """
        Serialize the most recent event logs as a JSON document.

        Parameters
        ----------
        limit : int

        Returns
        -------
        Tuple[str, ExportResponse]
        """
        m = _models()
        db = self._db
        now = datetime.now(timezone.utc)

        result = await db.execute(
            select(m.RealtimeEventLog).order_by(desc(m.RealtimeEventLog.id)).limit(limit)
        )
        rows = result.scalars().all()

        records = [self._row_to_log_item(r).model_dump() for r in rows]
        content = json.dumps(records, default=str, indent=2)

        meta = ExportResponse(
            format="json",
            record_count=len(records),
            generated_at=now,
            filename=f"realtime_events_export_{now:%Y%m%d_%H%M%S}.json",
        )
        return content, meta

    # ------------------------------------------------------------------
    # 10. Export — CSV
    # ------------------------------------------------------------------

    async def export_csv(self, limit: int = DEFAULT_EXPORT_LIMIT) -> Tuple[str, ExportResponse]:
        """
        Serialize the most recent event logs as a CSV document.

        Parameters
        ----------
        limit : int

        Returns
        -------
        Tuple[str, ExportResponse]
        """
        m = _models()
        db = self._db
        now = datetime.now(timezone.utc)

        result = await db.execute(
            select(m.RealtimeEventLog).order_by(desc(m.RealtimeEventLog.id)).limit(limit)
        )
        rows = result.scalars().all()

        buffer = io.StringIO()
        fieldnames = ["id", "event_type", "campaign_id", "ip_address", "score", "line_text", "created_at"]
        writer = csv.DictWriter(buffer, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "id": r.id,
                    "event_type": r.event_type,
                    "campaign_id": r.campaign_id,
                    "ip_address": r.ip_address,
                    "score": r.score,
                    "line_text": r.line_text,
                    "created_at": r.created_at.isoformat() if r.created_at else "",
                }
            )
        content = buffer.getvalue()

        meta = ExportResponse(
            format="csv",
            record_count=len(rows),
            generated_at=now,
            filename=f"realtime_events_export_{now:%Y%m%d_%H%M%S}.csv",
        )
        return content, meta

    # ------------------------------------------------------------------
    # 11. Pause Stream
    # ------------------------------------------------------------------

    async def pause_stream(self, paused_by: Optional[str] = None) -> StreamControlResponse:
        """
        Persist a paused stream state.

        Parameters
        ----------
        paused_by : Optional[str]

        Returns
        -------
        StreamControlResponse
        """
        db = self._db
        state = await self._get_or_create_control_state()
        now = datetime.now(timezone.utc)

        state.is_paused = True
        state.paused_at = now
        state.paused_by = paused_by
        await db.commit()
        await db.refresh(state)

        return StreamControlResponse(
            is_paused=state.is_paused,
            paused_at=state.paused_at,
            paused_by=state.paused_by,
            message="Stream paused.",
        )

    # ------------------------------------------------------------------
    # 12. Resume Stream
    # ------------------------------------------------------------------

    async def resume_stream(self) -> StreamControlResponse:
        """
        Clear the paused stream state.

        Returns
        -------
        StreamControlResponse
        """
        db = self._db
        state = await self._get_or_create_control_state()

        state.is_paused = False
        state.paused_at = None
        state.paused_by = None
        await db.commit()
        await db.refresh(state)

        return StreamControlResponse(
            is_paused=state.is_paused,
            paused_at=state.paused_at,
            paused_by=state.paused_by,
            message="Stream resumed.",
        )

    # ------------------------------------------------------------------
    # 13. Reset Fraud Counter  (non-destructive — moves a baseline
    # timestamp; no rows are deleted, preserving the audit trail)
    # ------------------------------------------------------------------

    async def reset_fraud_counter(self) -> FraudResetResponse:
        """
        Move the fraud-counter reset baseline forward to now, so
        "N Fraud Blocked" reads 0 going forward without deleting any
        RealtimeEventLog history.

        Returns
        -------
        FraudResetResponse
        """
        db = self._db
        state = await self._get_or_create_control_state()
        now = datetime.now(timezone.utc)

        state.fraud_counter_reset_at = now
        await db.commit()
        await db.refresh(state)

        return FraudResetResponse(
            fraud_blocked_today=0,
            reset_at=now,
            message="Fraud blocked counter reset (baseline updated; history preserved).",
        )

    # ------------------------------------------------------------------
    # Live snapshot  (used by WebSocket)
    # ------------------------------------------------------------------

    async def get_live_snapshot(self) -> RealtimeEventsLiveSnapshot:
        """
        Lightweight combined snapshot for the WebSocket initial payload.

        Returns
        -------
        RealtimeEventsLiveSnapshot
        """
        metrics = await self.get_summary_metrics()
        distribution = await self.get_distribution()
        recent = await self.get_logs(limit=5)

        return RealtimeEventsLiveSnapshot(
            metrics=metrics,
            distribution=distribution,
            recent_events=recent.items,
            timestamp=datetime.now(timezone.utc),
        )

    # ------------------------------------------------------------------
    # Metrics tick  (DB-backed variant; the WS push loop uses the
    # simulator's in-memory get_metrics_tick_payload() instead for lower
    # overhead — this remains available for any future REST polling
    # consumer.)
    # ------------------------------------------------------------------

    async def get_metrics_tick(self) -> MetricsTickPayload:
        """
        Lightweight metrics-only payload, cheaper than the full
        get_summary_metrics() computation.

        Returns
        -------
        MetricsTickPayload
        """
        metrics = await self.get_summary_metrics()

        return MetricsTickPayload(
            events_per_second=metrics.events_per_second,
            kafka_latency_ms=metrics.kafka_latency_ms,
            total_events_today=metrics.total_events_today,
            fraud_blocked_today=metrics.fraud_blocked_today,
        )