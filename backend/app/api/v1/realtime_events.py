"""
Real-Time Events REST API router.

Prefix  : /api/v1/realtime-events
Tag     : Real-Time Events

All endpoints are async, use response_model validation, and delegate
entirely to RealtimeEventsService.  HTTPException is raised on known error
conditions; unhandled exceptions propagate to the global exception handler.

Pagination notes
----------------
`GET /logs` uses cursor-based pagination (`limit` / `before`) so the live
console pane can page backwards through history without missing or
duplicating rows as new events are appended.

Export notes
------------
`GET /export` returns the raw file content directly (application/json or
text/csv) with a Content-Disposition header, rather than response_model
validation, since the payload is a downloadable document.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.schemas.realtime_events import (
    EventDistributionResponse,
    EventLogListResponse,
    EventLogSearchResponse,
    FraudResetResponse,
    LatencySeriesResponse,
    MetricsSummaryResponse,
    NodesActiveResponse,
    StreamControlResponse,
    StreamStatusResponse,
    SystemPatchResponse,
)
from app.services.realtime_events_service import RealtimeEventsService

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/realtime-events",
    tags=["Real-Time Events"],
)


# ---------------------------------------------------------------------------
# Dependency — RealtimeEventsService factory
# ---------------------------------------------------------------------------

async def get_realtime_events_service(
    db: AsyncSession = Depends(get_db),
) -> RealtimeEventsService:
    """Provide a RealtimeEventsService with an injected async DB session."""
    return RealtimeEventsService(db=db)


# ---------------------------------------------------------------------------
# 1. Service Status Badges
# ---------------------------------------------------------------------------

@router.get(
    "/status",
    response_model=StreamStatusResponse,
    summary="Infrastructure Status Badges",
    description=(
        "Returns the current status for Kafka, ML Pipeline, Fraud Engine, "
        "and Redis Cache — backs the four status badges in the header strip."
    ),
    status_code=status.HTTP_200_OK,
)
async def get_status(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> StreamStatusResponse:
    try:
        return await service.get_status()
    except Exception as exc:
        logger.exception("Failed to fetch service status")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not retrieve service status.",
        ) from exc


# ---------------------------------------------------------------------------
# 2. Pause Stream
# ---------------------------------------------------------------------------

@router.post(
    "/stream/pause",
    response_model=StreamControlResponse,
    summary="Pause Live Stream",
    description=(
        "Pauses the live event stream. Persists the paused state so it "
        "survives a server restart or a new dashboard session."
    ),
    status_code=status.HTTP_200_OK,
)
async def pause_stream(
    paused_by: Optional[str] = Query(default=None, description="Identifier of the user pausing the stream"),
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> StreamControlResponse:
    try:
        return await service.pause_stream(paused_by=paused_by)
    except Exception as exc:
        logger.exception("Failed to pause stream")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not pause the live stream.",
        ) from exc


# ---------------------------------------------------------------------------
# 3. Resume Stream
# ---------------------------------------------------------------------------

@router.post(
    "/stream/resume",
    response_model=StreamControlResponse,
    summary="Resume Live Stream",
    description="Resumes a previously paused live event stream.",
    status_code=status.HTTP_200_OK,
)
async def resume_stream(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> StreamControlResponse:
    try:
        return await service.resume_stream()
    except Exception as exc:
        logger.exception("Failed to resume stream")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not resume the live stream.",
        ) from exc


# ---------------------------------------------------------------------------
# 4. Reset Fraud Counter
# ---------------------------------------------------------------------------

@router.post(
    "/fraud-count/reset",
    response_model=FraudResetResponse,
    summary="Reset Fraud Blocked Counter",
    description=(
        "Resets the \"N Fraud Blocked\" counter to zero by moving the "
        "reset baseline forward to now. Non-destructive — no "
        "RealtimeEventLog rows are deleted, so fraud history remains "
        "queryable via /logs and /export."
    ),
    status_code=status.HTTP_200_OK,
)
async def reset_fraud_counter(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> FraudResetResponse:
    try:
        return await service.reset_fraud_counter()
    except Exception as exc:
        logger.exception("Failed to reset fraud counter")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not reset the fraud blocked counter.",
        ) from exc

# ---------------------------------------------------------------------------
# 5. Metrics Summary
# ---------------------------------------------------------------------------

@router.get(
    "/metrics/summary",
    response_model=MetricsSummaryResponse,
    summary="Top Stat Cards Summary",
    description=(
        "Returns Events/Second, Total Events (Today), Kafka Latency, and "
        "Fraud Blocked counters shown at the top of the Real-Time Events screen."
    ),
    status_code=status.HTTP_200_OK,
)
async def get_metrics_summary(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> MetricsSummaryResponse:
    try:
        return await service.get_summary_metrics()
    except Exception as exc:
        logger.exception("Failed to compute metrics summary")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not compute metrics summary.",
        ) from exc


# ---------------------------------------------------------------------------
# 6. Event Distribution
# ---------------------------------------------------------------------------

@router.get(
    "/metrics/distribution",
    response_model=EventDistributionResponse,
    summary="Event Distribution Panel",
    description="Returns today's Clicks / Fraud / Preds / SHAP event counts.",
    status_code=status.HTTP_200_OK,
)
async def get_distribution(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> EventDistributionResponse:
    try:
        return await service.get_distribution()
    except Exception as exc:
        logger.exception("Failed to compute event distribution")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not compute event distribution.",
        ) from exc


# ---------------------------------------------------------------------------
# 7. Latency Chart
# ---------------------------------------------------------------------------

@router.get(
    "/metrics/latencies",
    response_model=LatencySeriesResponse,
    summary="Latency Time Series",
    description=(
        "Returns Kafka latency data points within the requested trailing "
        "window (default 60 seconds) for the Latencies chart."
    ),
    status_code=status.HTTP_200_OK,
)
async def get_latency_chart(
    window: int = Query(default=60, ge=10, le=3600, description="Trailing window in seconds"),
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> LatencySeriesResponse:
    try:
        return await service.get_latency_chart(window_seconds=window)
    except Exception as exc:
        logger.exception("Failed to fetch latency chart data")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not retrieve latency chart data.",
        ) from exc


# ---------------------------------------------------------------------------
# 8. Nodes Active
# ---------------------------------------------------------------------------

@router.get(
    "/metrics/nodes",
    response_model=NodesActiveResponse,
    summary="Cluster Nodes Health",
    description="Returns healthy/total cluster node counts for the \"Nodes Active\" card.",
    status_code=status.HTTP_200_OK,
)
async def get_nodes(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> NodesActiveResponse:
    try:
        return await service.get_nodes()
    except Exception as exc:
        logger.exception("Failed to fetch cluster node health")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not retrieve cluster node health.",
        ) from exc


# ---------------------------------------------------------------------------
# 9. Event Log (console backfill)
# ---------------------------------------------------------------------------

@router.get(
    "/logs",
    response_model=EventLogListResponse,
    summary="Event Log Backfill",
    description=(
        "Cursor-paginated backfill of the live console pane, newest first. "
        "Pass `before` (an event id) to fetch older rows than a given cursor."
    ),
    status_code=status.HTTP_200_OK,
)
async def get_logs(
    limit: int = Query(default=50, ge=1, le=200, description="Max rows to return"),
    before: Optional[int] = Query(default=None, description="Fetch rows older than this event id"),
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> EventLogListResponse:
    try:
        return await service.get_logs(limit=limit, before=before)
    except Exception as exc:
        logger.exception("Failed to fetch event log backfill")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not retrieve event logs.",
        ) from exc


# ---------------------------------------------------------------------------
# 10. Search
# ---------------------------------------------------------------------------

@router.get(
    "/logs/search",
    response_model=EventLogSearchResponse,
    summary="Search Event Logs",
    description=(
        "Searches event logs, IP addresses, and campaign IDs matching the "
        "given query string. Backs the header search bar."
    ),
    status_code=status.HTTP_200_OK,
)
async def search_logs(
    q: str = Query(..., min_length=1, description="Search term — event logs, IPs, or campaign IDs"),
    limit: int = Query(default=50, ge=1, le=200, description="Max results to return"),
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> EventLogSearchResponse:
    try:
        return await service.search_logs(query=q, limit=limit)
    except Exception as exc:
        logger.exception("Failed to search event logs")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not search event logs.",
        ) from exc


# ---------------------------------------------------------------------------
# 11. Export
# ---------------------------------------------------------------------------

@router.get(
    "/export",
    summary="Export Event Logs",
    description=(
        "Exports the most recent event logs as a downloadable file. "
        "Set `format=json` for application/json or `format=csv` for text/csv. "
        "Not response_model-validated since the payload is a raw file body."
    ),
    status_code=status.HTTP_200_OK,
)
async def export_logs(
    format: str = Query(default="json", pattern="^(json|csv)$", description="Export format: json | csv"),
    limit: int = Query(default=1000, ge=1, le=10000, description="Max rows to export"),
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> Response:
    try:
        if format == "csv":
            content, meta = await service.export_csv(limit=limit)
            media_type = "text/csv"
        else:
            content, meta = await service.export_json(limit=limit)
            media_type = "application/json"

        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{meta.filename}"'},
        )
    except Exception as exc:
        logger.exception("Failed to export event logs (format=%s)", format)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not export event logs.",
        ) from exc


# ---------------------------------------------------------------------------
# 12. Latest AI Patch
# ---------------------------------------------------------------------------

@router.get(
    "/system/patch",
    response_model=SystemPatchResponse,
    summary="Latest AI Patch Info",
    description="Returns the most recently deployed patch version and description.",
    status_code=status.HTTP_200_OK,
)
async def get_patch_info(
    service: RealtimeEventsService = Depends(get_realtime_events_service),
) -> SystemPatchResponse:
    try:
        return await service.get_patch_info()
    except Exception as exc:
        logger.exception("Failed to fetch latest patch info")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not retrieve latest patch info.",
        ) from exc