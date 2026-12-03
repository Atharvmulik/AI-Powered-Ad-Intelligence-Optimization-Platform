"""
Pydantic schemas for the Real-Time Events module.

All response models are fully typed and validated.
Designed for Redis ring-buffer backfill, Kafka stream integration
(EventSimulatorService today), and WebSocket live push.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, ConfigDict


# ---------------------------------------------------------------------------
# 1. Service Health / Status Badges
# ---------------------------------------------------------------------------

class ServiceHealthItem(BaseModel):
    """Single infrastructure status badge (Kafka / ML Pipeline / Fraud Engine / Redis Cache)."""

    model_config = ConfigDict(from_attributes=True)

    service_name: str = Field(..., description="kafka | ml_pipeline | fraud_engine | redis_cache")
    status: str = Field(..., description="HEALTHY | SCANNING | ACTIVE | DEGRADED | DOWN")
    detail: Optional[str] = Field(None, description="Extra badge text, e.g. 'HIT RATE: 94%'")
    updated_at: datetime


class StreamStatusResponse(BaseModel):
    """Wrapper for all four status badges shown in the header strip."""

    model_config = ConfigDict(from_attributes=True)

    services: List[ServiceHealthItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 2. Stream Control — Pause / Resume
# ---------------------------------------------------------------------------

class StreamControlResponse(BaseModel):
    """Result of a Pause Stream / Resume Stream action."""

    model_config = ConfigDict(from_attributes=True)

    is_paused: bool
    paused_at: Optional[datetime] = None
    paused_by: Optional[str] = None
    message: str = Field(..., description="Human-readable confirmation, e.g. 'Stream paused.'")


# ---------------------------------------------------------------------------
# 3. Fraud Counter Reset
# ---------------------------------------------------------------------------

class FraudResetResponse(BaseModel):
    """Result of resetting the 'N Fraud Blocked' counter."""

    model_config = ConfigDict(from_attributes=True)

    fraud_blocked_today: int = Field(..., ge=0, description="Counter value after reset (0)")
    reset_at: datetime
    message: str = Field(default="Fraud blocked counter reset.")


# ---------------------------------------------------------------------------
# 4. Metrics Summary (top stat cards)
# ---------------------------------------------------------------------------

class MetricsSummaryResponse(BaseModel):
    """Events/Second, Total Events (Today), Kafka Latency, Fraud Blocked counters."""

    model_config = ConfigDict(from_attributes=True)

    events_per_second: float = Field(..., ge=0.0)
    events_per_second_delta_pct: float = Field(..., description="e.g. +12.0 for '+12%'")
    total_events_today: int = Field(..., ge=0)
    total_events_target: int = Field(..., ge=0, description="Target shown alongside, e.g. 100,000,000")
    kafka_latency_ms: float = Field(..., ge=0.0)
    kafka_latency_status: str = Field(..., description="normal | high_load")
    fraud_blocked_today: int = Field(..., ge=0)


# ---------------------------------------------------------------------------
# 5. Event Distribution panel
# ---------------------------------------------------------------------------

class EventDistributionResponse(BaseModel):
    """Clicks / Fraud / Preds / SHAP counts for the Event Distribution panel."""

    model_config = ConfigDict(from_attributes=True)

    clicks_count: int = Field(..., ge=0)
    fraud_count: int = Field(..., ge=0)
    preds_count: int = Field(..., ge=0)
    shap_count: int = Field(..., ge=0)
    captured_at: datetime


# ---------------------------------------------------------------------------
# 6. Latencies (60s) chart
# ---------------------------------------------------------------------------

class LatencyPoint(BaseModel):
    """Single point on the 60-second latency sparkline."""

    model_config = ConfigDict(from_attributes=True)

    timestamp: datetime
    latency_ms: float = Field(..., ge=0.0)


class LatencySeriesResponse(BaseModel):
    """Time-series payload backing the Latencies (60s) chart."""

    model_config = ConfigDict(from_attributes=True)

    window: str = Field(default="60s", description="Requested window, e.g. '60s'")
    points: List[LatencyPoint] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 7. Nodes Active card
# ---------------------------------------------------------------------------

class ClusterNodeItem(BaseModel):
    """Single cluster node row."""

    model_config = ConfigDict(from_attributes=True)

    node_name: str
    region: str
    is_healthy: bool
    last_heartbeat: datetime


class NodesActiveResponse(BaseModel):
    """'Nodes Active' card, e.g. '14/14 healthy clusters processing in US-EAST-1'."""

    model_config = ConfigDict(from_attributes=True)

    healthy_nodes: int = Field(..., ge=0)
    total_nodes: int = Field(..., ge=0)
    region: str
    nodes: List[ClusterNodeItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 8. Latest AI Patch card
# ---------------------------------------------------------------------------

class SystemPatchResponse(BaseModel):
    """'Latest AI Patch' card."""

    model_config = ConfigDict(from_attributes=True)

    version: str = Field(..., description="e.g. 'V-2.404'")
    description: Optional[str] = Field(None, description="e.g. 'Improved Fraud Detection'")
    deployed_at: datetime


# ---------------------------------------------------------------------------
# 9. Event Log (console pane)
# ---------------------------------------------------------------------------

class EventLogItemResponse(BaseModel):
    """Single rendered console line."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: str = Field(..., description="CLICK | FRAUD | PRED | SHAP")
    campaign_id: Optional[str] = None
    ip_address: Optional[str] = None
    score: Optional[float] = None
    line_text: Optional[str] = Field(None, description="Fully rendered console line")
    payload: Optional[Dict[str, Any]] = None
    created_at: datetime


class EventLogListResponse(BaseModel):
    """Paginated / cursor-based backfill of the console pane."""

    model_config = ConfigDict(from_attributes=True)

    items: List[EventLogItemResponse] = Field(default_factory=list)
    next_cursor: Optional[int] = Field(None, description="Pass as `before` to fetch the next older page")
    has_more: bool = Field(default=False)


# ---------------------------------------------------------------------------
# 10. Search
# ---------------------------------------------------------------------------

class EventLogSearchResponse(BaseModel):
    """Results for the 'Search event logs, IPs, or campaign IDs...' bar."""

    model_config = ConfigDict(from_attributes=True)

    query: str
    results: List[EventLogItemResponse] = Field(default_factory=list)
    total_matches: int = Field(..., ge=0)


# ---------------------------------------------------------------------------
# 11. Export
# ---------------------------------------------------------------------------

class ExportResponse(BaseModel):
    """Metadata describing a generated export (JSON or CSV)."""

    model_config = ConfigDict(from_attributes=True)

    format: str = Field(..., description="json | csv")
    record_count: int = Field(..., ge=0)
    generated_at: datetime
    filename: str = Field(..., description="e.g. 'realtime_events_export_20260702.csv'")


# ---------------------------------------------------------------------------
# 12. WebSocket — Event frame
# ---------------------------------------------------------------------------

class RealtimeEventPayload(BaseModel):
    """`data` field of a WS frame with type == 'event'."""

    model_config = ConfigDict(from_attributes=True)

    ts: str = Field(..., description="Display timestamp, e.g. '13:12:32'")
    kind: str = Field(..., description="CLICK | FRAUD | PRED | SHAP")
    line: str = Field(..., description="Fully rendered console line")
    campaign_id: Optional[str] = None


class RealtimeEventStreamMessage(BaseModel):
    """Full WS envelope pushed for a new event line."""

    model_config = ConfigDict(from_attributes=True)

    type: Literal["event"] = "event"
    data: RealtimeEventPayload


# ---------------------------------------------------------------------------
# 13. WebSocket — Metrics tick frame
# ---------------------------------------------------------------------------

class MetricsTickPayload(BaseModel):
    """`data` field of a WS frame with type == 'metrics_tick'."""

    model_config = ConfigDict(from_attributes=True)

    events_per_second: float = Field(..., ge=0.0)
    kafka_latency_ms: float = Field(..., ge=0.0)
    total_events_today: Optional[int] = Field(None, ge=0)
    fraud_blocked_today: Optional[int] = Field(None, ge=0)


class MetricsTickStreamMessage(BaseModel):
    """Full WS envelope pushed on the periodic (~2s) metrics tick."""

    model_config = ConfigDict(from_attributes=True)

    type: Literal["metrics_tick"] = "metrics_tick"
    data: MetricsTickPayload


# ---------------------------------------------------------------------------
# 14. WebSocket — initial snapshot (sent once on connect)
# ---------------------------------------------------------------------------

class RealtimeEventsLiveSnapshot(BaseModel):
    """
    Initial payload sent immediately on WS connect so the UI doesn't render
    blank — mirrors DashboardLiveUpdate's role in dashboard_ws.py.
    """

    model_config = ConfigDict(from_attributes=True)

    metrics: MetricsSummaryResponse
    distribution: EventDistributionResponse
    recent_events: List[EventLogItemResponse] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=datetime.utcnow)