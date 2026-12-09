"""
AnalyticsService — Service layer for the Analytics module (Part 1).

All database access is encapsulated here. The API layer never touches SQLAlchemy
directly; it only calls these methods through dependency injection.

Design principles:
  - Async-first (AsyncSession / asyncpg)
  - Single-responsibility per method
  - Typed return values matching Pydantic schemas
  - Raw SQL via sqlalchemy.text() — no ORM, no query builder
  - Graceful error handling with structured logging
  - Future-ready comments for Redis caching and Kafka event publishing
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.cache import apply_cache
from app.schemas.analytics import (
    AIGrowthPredictionResponse,
    AnalyticsLiveUpdate,
    AnalyticsOverviewResponse,
    AnalyticsTerminalResponse,
    CampaignPerformanceResponse,
    CTRDataPoint,
    CTRTrendResponse,
    CTRUpdate,
    ClickDistributionResponse,
    ConversionFunnelResponse,
    DeviceSplitResponse,
    EngagementResponse,
    FraudMonitorResponse,
    FraudMonitorUpdate,
    GrowthForecastPoint,
    PieChartItem,
    ReportResponse,
    ScheduledReportResponse,
    TerminalLogUpdate,
    TopAdAnalyticsResponse,
    UserInterestResponse,
    PlacementPerformanceResponse,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ACTIVE_USER_WINDOW_MINUTES: int = 15
CTR_HISTORY_POINTS: int = 20
TOP_ADS_LIMIT: int = 5
FRAUD_LIMIT: int = 20
TERMINAL_LIMIT: int = 50
EVENTS_PER_SECOND_WINDOW_MINUTES: int = 1
PREVIOUS_WINDOW_HOURS: int = 24
TARGET_CTR: float = 5.0  # Platform-wide target CTR threshold (%)
AVERAGE_CPC_USD: float = 0.50  # Estimated cost-per-click used for budget calculations


# ---------------------------------------------------------------------------
# Service class
# ---------------------------------------------------------------------------


# Clicks whose matching prediction was scored as fraud are excluded from "effective" CTR. The
# match is the same one the Dashboard uses: timestamp + user + ad + campaign.
FRAUD_FLAG_THRESHOLD: float = 0.5

# ML panels look at the most recent day of traffic.
ML_WINDOW_HOURS: int = 24
ML_LATENCY_TARGET_MS: float = 30.0   # PRD: ML inference must complete within 30 ms
AUC_SAMPLE_LIMIT: int = 5000
SHAP_TOP_FEATURES: int = 8
RECOMMENDATION_TOP_ADS: int = 6
FORECAST_MIN_DAY_IMPRESSIONS: int = 100   # a day needs this many impressions to count
FORECAST_HIGH = (5, 0.6)                  # (days, R-squared)
FORECAST_MEDIUM = (4, 0.3)

def _fraud_flagged_sql(alias: str = "ce") -> str:
    """SQL boolean: the click_events row ``alias`` was scored as fraud by the ML pipeline."""
    return (
        "EXISTS (SELECT 1 FROM ml_prediction_logs mp "
        f"WHERE mp.timestamp = {alias}.timestamp AND mp.user_id = {alias}.user_id "
        f"AND mp.ad_id = {alias}.ad_id AND mp.campaign_id = {alias}.campaign_id "
        f"AND mp.fraud_probability >= {FRAUD_FLAG_THRESHOLD})"
    )


MAX_RANGE_DAYS: int = 366


@dataclass(frozen=True)
class DateRange:
    """A UTC time window: ``start`` is inclusive, ``end`` is exclusive."""

    start: datetime
    end: datetime

    def label(self) -> str:
        last_day = self.end - timedelta(days=1)
        return f"{self.start:%Y-%m-%d} to {last_day:%Y-%m-%d}"


def _parse_boundary(value: str, is_end: bool) -> datetime:
    raw = value.strip()
    try:
        if len(raw) == 10:  # YYYY-MM-DD: an end date includes the whole day
            day = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return day + timedelta(days=1) if is_end else day
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid date '{value}'. Use YYYY-MM-DD or ISO 8601.") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_date_range(start: Optional[str], end: Optional[str]) -> Optional[DateRange]:
    """Turn ``start``/``end`` query values into a DateRange (None when neither is given)."""
    if not start and not end:
        return None
    if not start or not end:
        raise ValueError("Provide both start and end, or neither.")
    range_start = _parse_boundary(start, is_end=False)
    range_end = _parse_boundary(end, is_end=True)
    if range_end <= range_start:
        raise ValueError("end must be after start.")
    if (range_end - range_start).days > MAX_RANGE_DAYS:
        raise ValueError(f"The range cannot exceed {MAX_RANGE_DAYS} days.")
    return DateRange(range_start, range_end)


def _range_filter(column: str, date_range: Optional[DateRange]) -> tuple[str, Dict[str, Any]]:
    """SQL fragment (starting with AND) and bind parameters restricting ``column`` to the range."""
    if date_range is None:
        return "", {}
    return (
        # Explicit casts keep this working whether the column is timestamp or timestamptz.
        f"AND {column} >= CAST(:range_start AS TIMESTAMPTZ) AND {column} < CAST(:range_end AS TIMESTAMPTZ)",
        {"range_start": date_range.start, "range_end": date_range.end},
    )


def _percentage(part: Any, whole: Any) -> float:
    part_value = float(part or 0)
    whole_value = float(whole or 0)
    return round(part_value / whole_value * 100.0, 2) if whole_value > 0 else 0.0


class AnalyticsService:
    """
    All analytics-related database operations.

    Instantiated per-request via FastAPI dependency injection, receiving an
    AsyncSession that is managed (committed / rolled back) by the caller.

    Future extensions:
      - Inject a Redis client for hot-path caching (overview, ctr_trend)
      - Inject a Kafka consumer to derive engagement signals from the event stream
    """

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # 1. Analytics Overview
    # ------------------------------------------------------------------

    async def get_overview(self) -> AnalyticsOverviewResponse:
        """
        Compute top-level analytics dashboard KPIs from click_events,
        fraud_events, ml_prediction_logs, and users tables.

        Returns current-window values and previous-window equivalents for
        period-over-period comparison cards.

        TODO (Redis): cache result for 10 s to reduce DB read pressure at scale.
        """
        try:
            now_utc = datetime.utcnow()
            window_start = now_utc - timedelta(minutes=ACTIVE_USER_WINDOW_MINUTES)
            prev_window_start = window_start - timedelta(hours=PREVIOUS_WINDOW_HOURS)
            prev_window_end = now_utc - timedelta(hours=PREVIOUS_WINDOW_HOURS)
            one_minute_ago = now_utc - timedelta(minutes=EVENTS_PER_SECOND_WINDOW_MINUTES)
            prev_one_minute_ago = one_minute_ago - timedelta(hours=PREVIOUS_WINDOW_HOURS)
            today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

            # ------------------------------------------------------------------
            # Active users — distinct user_id in click_events in last 15 min
            # ------------------------------------------------------------------
            au_result = await self.db.execute(
                text(
                    """
                    SELECT
                        COUNT(DISTINCT user_id) FILTER (
                            WHERE timestamp >= :window_start
                        ) AS current_au,
                        COUNT(DISTINCT user_id) FILTER (
                            WHERE timestamp >= :prev_window_start
                              AND timestamp <  :prev_window_end
                        ) AS previous_au
                    FROM click_events
                    WHERE timestamp >= :prev_window_start
                    """
                ),
                {
                    "window_start": window_start,
                    "prev_window_start": prev_window_start,
                    "prev_window_end": prev_window_end,
                },
            )
            au_row = au_result.mappings().one_or_none()
            active_users = int(au_row["current_au"] if au_row else 0)
            previous_active_users = int(au_row["previous_au"] if au_row else 0)

            # ------------------------------------------------------------------
            # Events per second — count clicks in last minute / 60
            # ------------------------------------------------------------------
            eps_result = await self.db.execute(
                text(
                    """
                    SELECT
                        COUNT(*) FILTER (
                            WHERE timestamp >= :one_minute_ago
                        ) AS current_events,
                        COUNT(*) FILTER (
                            WHERE timestamp >= :prev_one_minute_ago
                              AND timestamp <  :prev_window_end
                        ) AS previous_events
                    FROM click_events
                    WHERE timestamp >= :prev_one_minute_ago
                    """
                ),
                {
                    "one_minute_ago": one_minute_ago,
                    "prev_one_minute_ago": prev_one_minute_ago,
                    "prev_window_end": prev_window_end,
                },
            )
            eps_row = eps_result.mappings().one_or_none()
            events_per_second = round(float(eps_row["current_events"] if eps_row else 0) / 60.0, 2)
            previous_events_per_second = round(
                float(eps_row["previous_events"] if eps_row else 0) / 60.0, 2
            )

            # ------------------------------------------------------------------
            # Average bid latency — from ml_prediction_logs
            # ------------------------------------------------------------------
            lat_result = await self.db.execute(
                text(
                    """
                    SELECT
                        AVG(inference_latency_ms) FILTER (
                            WHERE timestamp >= :today_start
                        ) AS current_lat,
                        AVG(inference_latency_ms) FILTER (
                            WHERE timestamp >= :prev_window_start
                              AND timestamp <  :prev_window_end
                        ) AS previous_lat
                    FROM ml_prediction_logs
                    WHERE timestamp >= :prev_window_start
                    """
                ),
                {
                    "today_start": today_start,
                    "prev_window_start": prev_window_start,
                    "prev_window_end": prev_window_end,
                },
            )
            lat_row = lat_result.mappings().one_or_none()
            avg_bid_latency_ms = round(float(lat_row["current_lat"] or 0.0), 2)
            previous_bid_latency_ms = round(float(lat_row["previous_lat"] or 0.0), 2)

            # ------------------------------------------------------------------
            # Fraud rate — share of scored traffic flagged as fraud (%)
            # ------------------------------------------------------------------
            fraud_result = await self.db.execute(
                text(
                    f"""
                    SELECT
                        COUNT(*) FILTER (
                            WHERE timestamp >= :today_start
                        ) AS current_total,
                        COUNT(*) FILTER (
                            WHERE fraud_probability >= {FRAUD_FLAG_THRESHOLD}
                              AND timestamp >= :today_start
                        ) AS current_flagged,
                        COUNT(*) FILTER (
                            WHERE timestamp >= :prev_window_start
                              AND timestamp <  :prev_window_end
                        ) AS previous_total,
                        COUNT(*) FILTER (
                            WHERE fraud_probability >= {FRAUD_FLAG_THRESHOLD}
                              AND timestamp >= :prev_window_start
                              AND timestamp <  :prev_window_end
                        ) AS previous_flagged
                    FROM ml_prediction_logs
                    WHERE timestamp >= :prev_window_start
                    """
                ),
                {
                    "today_start": today_start,
                    "prev_window_start": prev_window_start,
                    "prev_window_end": prev_window_end,
                },
            )
            fraud_row = fraud_result.mappings().one_or_none()
            fraud_rate = _percentage(
                fraud_row["current_flagged"] if fraud_row else 0,
                fraud_row["current_total"] if fraud_row else 0,
            )
            previous_fraud_rate = _percentage(
                fraud_row["previous_flagged"] if fraud_row else 0,
                fraud_row["previous_total"] if fraud_row else 0,
            )

            # ------------------------------------------------------------------
            # Current CTR — actual clicks / impressions today (fraud-filtered + raw)
            # ------------------------------------------------------------------
            ctr_result = await self.db.execute(
                text(
                    f"""
                    SELECT
                        COUNT(*) FILTER (WHERE ce.clicked)       AS raw_clicks,
                        COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                          THEN 1 ELSE 0 END), 0) AS effective_clicks,
                        COUNT(*) FILTER (WHERE NOT ce.clicked)   AS impressions,
                        AVG(ce.predicted_ctr)                    AS predicted
                    FROM click_events ce
                    WHERE ce.timestamp >= :today_start
                    """
                ),
                {"today_start": today_start},
            )
            ctr_row = ctr_result.mappings().one_or_none()
            ctr_impressions = ctr_row["impressions"] if ctr_row else 0
            current_ctr = _percentage(ctr_row["effective_clicks"] if ctr_row else 0, ctr_impressions)
            raw_ctr = _percentage(ctr_row["raw_clicks"] if ctr_row else 0, ctr_impressions)
            predicted_ctr = (
                round(float(ctr_row["predicted"]) * 100.0, 2)
                if ctr_row and ctr_row["predicted"] is not None
                else None
            )

            # ------------------------------------------------------------------
            # Summary string derived from computed KPIs
            # ------------------------------------------------------------------
            summary = (
                f"{active_users} active users · "
                f"{events_per_second} events/s · "
                f"CTR {current_ctr}% · "
                f"Fraud rate {fraud_rate}% · "
                f"Avg latency {avg_bid_latency_ms} ms"
            )

            return AnalyticsOverviewResponse(
                active_users=active_users,
                previous_active_users=previous_active_users,
                events_per_second=events_per_second,
                previous_events_per_second=previous_events_per_second,
                avg_bid_latency=avg_bid_latency_ms,
                previous_avg_bid_latency=previous_bid_latency_ms,
                fraud_rate=fraud_rate,
                previous_fraud_rate=previous_fraud_rate,
                current_ctr=current_ctr,
                raw_ctr=raw_ctr,
                predicted_ctr=predicted_ctr,
                summary=summary,
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_overview failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 2. CTR Trend
    # ------------------------------------------------------------------

    async def get_ctr_trend(self) -> CTRTrendResponse:
        """
        Return a rolling CTR graph composed of the last 20 one-minute
        time buckets, derived from date_trunc on click_events.timestamp.

        TODO (Redis): maintain a sorted set of per-minute CTR snapshots
        for sub-millisecond reads on high-traffic deployments.
        """
        try:
            result = await self.db.execute(
                text(
                    f"""
                    WITH buckets AS (
                        SELECT
                            date_trunc('minute', ce.timestamp)            AS bucket,
                            COUNT(*) FILTER (WHERE ce.clicked)            AS raw_clicks,
                            COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                              THEN 1 ELSE 0 END), 0)      AS effective_clicks,
                            COUNT(*) FILTER (WHERE NOT ce.clicked)        AS impressions,
                            AVG(ce.predicted_ctr)                         AS predicted,
                            COUNT(*)                                      AS events
                        FROM click_events ce
                        WHERE ce.timestamp >= NOW() - INTERVAL '20 minutes'
                        GROUP BY bucket
                        ORDER BY bucket DESC
                        LIMIT :limit
                    )
                    SELECT bucket, raw_clicks, effective_clicks, impressions, predicted, events
                    FROM buckets
                    ORDER BY bucket ASC
                    """
                ),
                {"limit": CTR_HISTORY_POINTS},
            )
            rows = result.mappings().all()

            points: List[CTRDataPoint] = [
                CTRDataPoint(
                    timestamp=row["bucket"].strftime("%H:%M:%S"),
                    ctr=_percentage(row["effective_clicks"], row["impressions"]),
                    predicted_ctr=(
                        round(float(row["predicted"]) * 100.0, 2) if row["predicted"] is not None else None
                    ),
                    raw_ctr=_percentage(row["raw_clicks"], row["impressions"]),
                    events=int(row["events"]),
                )
                for row in rows
            ]

            # Current CTR = fraud-filtered clicks / impressions across all returned buckets
            current_ctr = _percentage(
                sum(int(r["effective_clicks"] or 0) for r in rows),
                sum(int(r["impressions"] or 0) for r in rows),
            )

            total_impressions = sum(int(r["impressions"] or 0) for r in rows)
            predicted_rows = [r for r in rows if r["predicted"] is not None]
            predicted_events = sum(int(r["events"]) for r in predicted_rows)
            return CTRTrendResponse(
                current_ctr=current_ctr,
                current_raw_ctr=_percentage(sum(int(r["raw_clicks"] or 0) for r in rows), total_impressions),
                current_predicted_ctr=(
                    round(sum(float(r["predicted"]) * int(r["events"]) for r in predicted_rows) / predicted_events * 100.0, 2)
                    if predicted_events
                    else None
                ),
                target_ctr=TARGET_CTR,
                points=points,
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_ctr_trend failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 3. Click Distribution
    # ------------------------------------------------------------------

    async def get_click_distribution(self, date_range: Optional[DateRange] = None) -> ClickDistributionResponse:
        """
        Return click distribution across logical advertising channels.

        Since the current schema does not store an explicit channel,
        derive a stable channel from campaign_id so the frontend can
        render a meaningful distribution without requiring schema changes.
        """
        try:
            range_sql, range_params = _range_filter("ce.timestamp", date_range)
            result = await self.db.execute(
                text(
                    f"""
                    WITH channel_clicks AS (
                        SELECT
                            CASE
                                WHEN MOD(ce.campaign_id, 4) = 0 THEN 'Search Ads'
                                WHEN MOD(ce.campaign_id, 4) = 1 THEN 'Social Media'
                                WHEN MOD(ce.campaign_id, 4) = 2 THEN 'Display Ads'
                                ELSE 'Video Ads'
                            END AS channel,
                            COUNT(*) AS clicks
                        FROM click_events ce
                        WHERE ce.campaign_id IS NOT NULL {range_sql}
                        GROUP BY
                            CASE
                                WHEN MOD(ce.campaign_id, 4) = 0 THEN 'Search Ads'
                                WHEN MOD(ce.campaign_id, 4) = 1 THEN 'Social Media'
                                WHEN MOD(ce.campaign_id, 4) = 2 THEN 'Display Ads'
                                ELSE 'Video Ads'
                            END
                    ),
                    totals AS (
                        SELECT SUM(clicks) AS grand_total
                        FROM channel_clicks
                    )
                    SELECT
                        cc.channel,
                        cc.clicks,
                        ROUND(
                            (cc.clicks::numeric / NULLIF(t.grand_total, 0)) * 100,
                            2
                        ) AS percentage,
                        t.grand_total
                    FROM channel_clicks cc
                    CROSS JOIN totals t
                    ORDER BY cc.clicks DESC;
                    """
                ), range_params
            )

            rows = result.mappings().all()

            total_clicks = int(rows[0]["grand_total"]) if rows else 0

            channels = [
                PieChartItem(
                    label=row["channel"],
                    percentage=float(row["percentage"] or 0),
                    clicks=int(row["clicks"]),
                )
                for row in rows
            ]

            return ClickDistributionResponse(
                total_clicks=total_clicks,
                channels=channels,
            )

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_click_distribution failed: %s",
                exc,
            )
            raise

    # ------------------------------------------------------------------
    # 4. Engagement Analytics
    # ------------------------------------------------------------------

    async def get_engagement(self, date_range: Optional[DateRange] = None) -> EngagementResponse:
        """
        Derive engagement metrics using existing database tables.

        Metrics:
        - Average session duration (estimated from clicks)
        - Returning users
        - Bounce rate
        - Engagement score
        """
        try:
            range_sql, range_params = _range_filter("timestamp", date_range)
            result = await self.db.execute(
                text(
                    f"""
                    WITH user_activity AS (
                        SELECT
                            user_id,
                            COUNT(*) AS clicks
                        FROM click_events
                        WHERE 1 = 1 {range_sql}
                        GROUP BY user_id
                    )

                    SELECT
                        ROUND((AVG(clicks * 30))::numeric, 2) AS avg_duration_seconds,

                        COUNT(*) FILTER (
                            WHERE clicks > 1
                        ) AS returning_users,

                        COUNT(*) FILTER (
                            WHERE clicks = 1
                        ) AS bounced_users,

                        COUNT(*) AS total_users

                    FROM user_activity;
                    """
                ), range_params
            )

            row = result.mappings().one_or_none()

            if not row or row["total_users"] == 0:
                return EngagementResponse(
                    average_session_duration=0,
                    bounce_rate=0,
                    returning_users=0,
                    engagement_score=0,
                )

            avg_duration = float(row["avg_duration_seconds"] or 0)

            returning_users = int(row["returning_users"] or 0)

            bounced_users = int(row["bounced_users"] or 0)

            total_users = int(row["total_users"])

            bounce_rate = round(
                (bounced_users / total_users) * 100,
                2,
            )

            returning_percentage = (
                returning_users / total_users
            ) * 100

            engagement_score = round(
                (returning_percentage * 0.7)
                + ((100 - bounce_rate) * 0.3),
                1,
            )

            return EngagementResponse(
                average_session_duration=avg_duration,
                bounce_rate=bounce_rate,
                returning_users=returning_users,
                engagement_score=engagement_score,
            )

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_engagement failed: %s",
                exc,
            )
            raise

    # ------------------------------------------------------------------
    # 5. Device Split
    # ------------------------------------------------------------------

    async def get_device_split(self) -> DeviceSplitResponse:
        """
        Return the percentage distribution of users across device types
        using the device_type column on the users table.

        Device type values expected: 'Desktop', 'Mobile', 'Tablet'.
        Any unlisted device type is ignored in the percentage breakdown.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    WITH device_counts AS (
                        SELECT
                            device_type,
                            COUNT(*) AS cnt
                        FROM users
                        WHERE device_type IN ('Desktop', 'Mobile', 'Tablet')
                        GROUP BY device_type
                    ),
                    totals AS (
                        SELECT SUM(cnt) AS grand_total FROM device_counts
                    )
                    SELECT
                        dc.device_type,
                        ROUND(
                            (dc.cnt::numeric / NULLIF(t.grand_total, 0)) * 100,
                            2
                        ) AS percentage,
                        t.grand_total
                    FROM device_counts dc
                    CROSS JOIN totals t
                    ORDER BY dc.cnt DESC
                    """
                )
            )
            rows = result.mappings().all()

            totals = int(rows[0]["grand_total"]) if rows else 0
            pct_map: Dict[str, float] = {
                row["device_type"]: float(row["percentage"] or 0.0) for row in rows
            }

            return DeviceSplitResponse(
                desktop=pct_map.get("Desktop", 0.0),
                mobile=pct_map.get("Mobile", 0.0),
                tablet=pct_map.get("Tablet", 0.0),
                total_users=totals,
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_device_split failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 6. Top Performing Ads
    # ------------------------------------------------------------------

    async def get_top_ads(self, date_range: Optional[DateRange] = None) -> List[TopAdAnalyticsResponse]:
        """
        Return the top-performing campaigns ranked by fraud-filtered actual CTR.

        Uses:
            - click_events
            - ad_campaigns
            - ad_creatives

        Joins are performed using campaign_id because click_events.ad_id
        (VARCHAR) is not compatible with ad_creatives.ad_id (SERIAL).
        """
        try:
            range_sql, range_params = _range_filter("ce.timestamp", date_range)
            result = await self.db.execute(
                text(
                    f"""
                    WITH ad_stats AS (
                        SELECT
                            ce.campaign_id,
                            COUNT(*) FILTER (WHERE NOT ce.clicked) AS impressions,
                            COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                              THEN 1 ELSE 0 END), 0) AS effective_clicks
                        FROM click_events ce
                        WHERE ce.campaign_id IS NOT NULL {range_sql}
                        GROUP BY ce.campaign_id
                    ),
                    ranked AS (
                        SELECT
                            campaign_id,
                            COALESCE(
                                ROUND(effective_clicks::numeric / NULLIF(impressions, 0) * 100, 2), 0
                            ) AS ctr,
                            ROW_NUMBER() OVER (
                                ORDER BY effective_clicks::numeric / NULLIF(impressions, 0) DESC NULLS LAST,
                                         campaign_id
                            ) AS rank
                        FROM ad_stats
                    )
                    SELECT
                        r.rank,
                        ac.campaign_name,
                        COALESCE(ac.advertiser_id, 'Unknown') AS brand,
                        COALESCE(
                            (SELECT acr.category FROM ad_creatives acr
                             WHERE acr.campaign_id = r.campaign_id
                             ORDER BY acr.ad_id LIMIT 1),
                            'General'
                        ) AS category,
                        UPPER(ac.status) AS status,
                        r.ctr,
                        COALESCE(ac.revenue, 0) AS revenue
                    FROM ranked r
                    INNER JOIN ad_campaigns ac ON ac.campaign_id = r.campaign_id
                    WHERE r.rank <= :limit
                    ORDER BY r.rank
                    """
                ),
                {**range_params, "limit": TOP_ADS_LIMIT},
            )

            rows = result.mappings().all()

            return [
                TopAdAnalyticsResponse(
                    rank=int(row["rank"]),
                    campaign=row["campaign_name"],
                    brand=row["brand"],
                    category=row["category"],
                    status=row["status"],
                    ctr=float(row["ctr"] or 0),
                    revenue=float(row["revenue"] or 0),
                )
                for row in rows
            ]

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_top_ads failed: %s",
                exc,
            )
            raise
    # ------------------------------------------------------------------
    # 7. AI Growth Prediction
    # ------------------------------------------------------------------

    async def get_ai_growth_prediction(self) -> AIGrowthPredictionResponse:
        """Model statistics and a CTR trend forecast, all computed from real rows.

        - prediction_accuracy: calibration accuracy over the last 24 h.
        - click/fraud probability and recommendation score: last-24 h means (all-time if the
          window is empty).
        - growth_forecast / confidence: linear trend of daily fraud-filtered CTR over the last
          7 days; confidence is the fit's R-squared.
        """
        try:
            ml = await self._model_means()
            calibration = await self._calibration_stats()
            forecast = await self._ctr_trend_forecast()

            accuracy = calibration["calibration_accuracy"]
            return AIGrowthPredictionResponse(
                prediction_accuracy=round(float(accuracy), 2) if accuracy is not None else 0.0,
                recommendation_score=round(float(ml["avg_recommendation_score"] or 0.0), 4),
                fraud_probability=round(float(ml["avg_fraud_probability"] or 0.0), 4),
                click_probability=round(float(ml["avg_click_probability"] or 0.0), 4),
                growth_forecast=forecast["growth"],
                confidence=round(forecast["r_squared"] * 100.0, 2),
                forecast_confidence=forecast["confidence"],
                projected_ctr=forecast["projected"],
                daily_ctr=forecast["daily"],
                model_version=ml["latest_model_version"] or "v1.0",
            )

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_ai_growth_prediction failed: %s",
                exc,
            )
            raise

    async def _model_means(self) -> Dict[str, Any]:
        """Mean model outputs over the ML window, falling back to all time when it is empty."""
        query = """
            SELECT COUNT(*)                         AS n,
                   AVG(click_probability)           AS avg_click_probability,
                   AVG(fraud_probability)           AS avg_fraud_probability,
                   AVG(recommendation_score)        AS avg_recommendation_score,
                   MAX(model_version)               AS latest_model_version
            FROM ml_prediction_logs
            {where}
        """
        windowed = (
            await self.db.execute(
                text(query.format(where=f"WHERE timestamp >= NOW() - INTERVAL '{ML_WINDOW_HOURS} hours'"))
            )
        ).mappings().one()
        if int(windowed["n"] or 0) > 0:
            return dict(windowed)
        return dict((await self.db.execute(text(query.format(where="")))).mappings().one())

    @staticmethod
    def _rank_auc(scores: List[float], labels: List[int]) -> Optional[float]:
        """ROC AUC via the Mann-Whitney rank statistic; None when a class is missing."""
        import numpy as np
        from scipy.stats import rankdata

        y = np.asarray(labels, dtype=int)
        positives = int(y.sum())
        negatives = int(len(y) - positives)
        if positives == 0 or negatives == 0:
            return None
        ranks = rankdata(np.asarray(scores, dtype=float))
        return float((ranks[y == 1].sum() - positives * (positives + 1) / 2.0) / (positives * negatives))

    async def _calibration_stats(self) -> Dict[str, Any]:
        """Predicted-vs-actual statistics for click_events over the ML window."""
        window = f"timestamp >= NOW() - INTERVAL '{ML_WINDOW_HOURS} hours' AND predicted_ctr IS NOT NULL"
        summary = (
            await self.db.execute(
                text(
                    f"""
                    SELECT COUNT(*)                                       AS n,
                           AVG(predicted_ctr)                             AS mean_predicted,
                           AVG(clicked::int)                              AS actual_rate,
                           AVG(POWER(predicted_ctr - clicked::int, 2))    AS brier
                    FROM click_events
                    WHERE {window}
                    """
                )
            )
        ).mappings().one()
        bucket_rows = (
            await self.db.execute(
                text(
                    f"""
                    SELECT GREATEST(LEAST(width_bucket(predicted_ctr, 0, 1, 10), 10), 1) AS bin,
                           COUNT(*)              AS n,
                           AVG(predicted_ctr)    AS mean_predicted,
                           AVG(clicked::int)     AS actual_rate
                    FROM click_events
                    WHERE {window}
                    GROUP BY 1
                    ORDER BY 1
                    """
                )
            )
        ).mappings().all()
        sample = (
            await self.db.execute(
                text(
                    f"""
                    SELECT predicted_ctr, clicked::int AS clicked
                    FROM click_events
                    WHERE {window}
                    ORDER BY timestamp DESC
                    LIMIT {AUC_SAMPLE_LIMIT}
                    """
                )
            )
        ).all()

        n = int(summary["n"] or 0)
        actual_rate = float(summary["actual_rate"]) if summary["actual_rate"] is not None else None
        brier = float(summary["brier"]) if summary["brier"] is not None else None
        baseline = actual_rate * (1.0 - actual_rate) if actual_rate is not None else None
        skill = (1.0 - brier / baseline) if brier is not None and baseline else None

        buckets = [
            {
                "bin_start": round((int(row["bin"]) - 1) / 10.0, 1),
                "bin_end": round(int(row["bin"]) / 10.0, 1),
                "mean_predicted": float(row["mean_predicted"]),
                "actual_rate": float(row["actual_rate"]),
                "count": int(row["n"]),
            }
            for row in bucket_rows
        ]
        ece = (
            sum(b["count"] * abs(b["mean_predicted"] - b["actual_rate"]) for b in buckets) / n if n and buckets else None
        )
        return {
            "sample_size": n,
            "mean_predicted": float(summary["mean_predicted"]) if summary["mean_predicted"] is not None else None,
            "actual_rate": actual_rate,
            "brier_score": brier,
            "brier_baseline": baseline,
            "brier_skill": skill,
            "auc": self._rank_auc([r[0] for r in sample], [r[1] for r in sample]) if sample else None,
            "ece": ece,
            "calibration_accuracy": (100.0 * (1.0 - ece)) if ece is not None else None,
            "buckets": buckets,
        }

    @staticmethod
    def _forecast_from_daily(points: List[tuple]) -> Dict[str, Any]:
        import numpy as np
        if len(points) < 3:
            return {"growth": 0.0, "r_squared": 0.0, "projected": None, "confidence": "Low"}
        x = np.array([p[0] for p in points], dtype=float)
        y = np.array([p[1] for p in points], dtype=float)
        mean_ctr = float(y.mean())
        slope, intercept = np.polyfit(x - x[0], y, 1)
        fitted = slope * (x - x[0]) + intercept
        total = float(((y - mean_ctr) ** 2).sum())
        r2 = max(0.0, min(1.0, 1.0 - float(((y - fitted) ** 2).sum()) / total)) if total > 0 else 0.0
        projected = max(0.0, float(slope * (x[-1] + 1.0 - x[0]) + intercept))
        growth = (projected - mean_ctr) / mean_ctr * 100.0 if mean_ctr > 0 else 0.0
        days = len(points)
        if days >= FORECAST_HIGH[0] and r2 >= FORECAST_HIGH[1]:
            confidence = "High"
        elif days >= FORECAST_MEDIUM[0] and r2 >= FORECAST_MEDIUM[1]:
            confidence = "Medium"
        else:
            confidence = "Low"
        return {"growth": round(growth, 2), "r_squared": round(r2, 4), "projected": round(projected, 2), "confidence": confidence}

    async def _ctr_trend_forecast(self) -> Dict[str, Any]:
        rows = (await self.db.execute(text(f"""
            SELECT date_trunc('day', ce.timestamp) AS day,
                   COUNT(*) FILTER (WHERE NOT ce.clicked) AS impressions,
                   COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")} THEN 1 ELSE 0 END), 0) AS effective_clicks
            FROM click_events ce
            WHERE ce.timestamp >= date_trunc('day', NOW()) - INTERVAL '6 days'
              AND ce.timestamp <  date_trunc('day', NOW()) + INTERVAL '1 day'
            GROUP BY 1 ORDER BY 1"""))).mappings().all()
        usable = [r for r in rows if int(r["impressions"] or 0) >= FORECAST_MIN_DAY_IMPRESSIONS]
        daily = [{"day": str(r["day"])[:10], "ctr": _percentage(r["effective_clicks"], r["impressions"]),
                  "impressions": int(r["impressions"])} for r in usable]
        forecast = self._forecast_from_daily([(r["day"].toordinal(), d["ctr"]) for r, d in zip(usable, daily)])
        forecast["daily"] = daily
        return forecast

    # ------------------------------------------------------------------
    # Phase D: ML panels
    # ------------------------------------------------------------------

    async def get_model_performance(self) -> "ModelPerformanceResponse":
        """Calibration, Brier score, AUC and latency percentiles for the CTR model."""
        from app.schemas.analytics import CalibrationBucket, LatencyStats, ModelPerformanceResponse

        try:
            stats = await self._calibration_stats()
            latency = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT COUNT(*)                                                      AS n,
                               AVG(inference_latency_ms)                                     AS mean_ms,
                               percentile_cont(0.5)  WITHIN GROUP (ORDER BY inference_latency_ms) AS p50_ms,
                               percentile_cont(0.95) WITHIN GROUP (ORDER BY inference_latency_ms) AS p95_ms,
                               AVG((inference_latency_ms > {ML_LATENCY_TARGET_MS})::int)     AS over_target
                        FROM ml_prediction_logs
                        WHERE timestamp >= NOW() - INTERVAL '{ML_WINDOW_HOURS} hours'
                          AND inference_latency_ms IS NOT NULL
                        """
                    )
                )
            ).mappings().one()

            def _round(value: Any, digits: int = 4) -> Optional[float]:
                return round(float(value), digits) if value is not None else None

            return ModelPerformanceResponse(
                window_hours=ML_WINDOW_HOURS,
                sample_size=stats["sample_size"],
                mean_predicted=_round(stats["mean_predicted"]),
                actual_rate=_round(stats["actual_rate"]),
                brier_score=_round(stats["brier_score"]),
                brier_baseline=_round(stats["brier_baseline"]),
                brier_skill=_round(stats["brier_skill"]),
                auc=_round(stats["auc"]),
                ece=_round(stats["ece"]),
                calibration_accuracy=_round(stats["calibration_accuracy"], 2),
                buckets=[CalibrationBucket(**bucket) for bucket in stats["buckets"]],
                latency=LatencyStats(
                    sample_size=int(latency["n"] or 0),
                    mean_ms=_round(latency["mean_ms"], 2),
                    p50_ms=_round(latency["p50_ms"], 2),
                    p95_ms=_round(latency["p95_ms"], 2),
                    target_ms=ML_LATENCY_TARGET_MS,
                    over_target_share=_round(latency["over_target"]),
                ),
            )
        except Exception as exc:
            logger.exception("AnalyticsService.get_model_performance failed: %s", exc)
            raise

    async def get_fraud_breakdown(self) -> "FraudBreakdownResponse":
        """Fraud-score histogram plus the categories of flagged events."""
        from app.schemas.analytics import FraudBreakdownResponse, FraudCategoryItem, FraudScoreBucket

        try:
            window = f"timestamp >= NOW() - INTERVAL '{ML_WINDOW_HOURS} hours'"
            totals = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT COUNT(*)                                                  AS scored,
                               COUNT(*) FILTER (WHERE fraud_probability >= {FRAUD_FLAG_THRESHOLD}) AS flagged,
                               AVG(fraud_probability)                                    AS avg_prob
                        FROM ml_prediction_logs
                        WHERE {window}
                        """
                    )
                )
            ).mappings().one()
            histogram_rows = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT GREATEST(LEAST(width_bucket(fraud_probability, 0, 1, 10), 10), 1) AS bin,
                               COUNT(*) AS n
                        FROM ml_prediction_logs
                        WHERE {window} AND fraud_probability IS NOT NULL
                        GROUP BY 1
                        """
                    )
                )
            ).mappings().all()
            category_rows = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT fraud_category, COUNT(*) AS n, AVG(fraud_score) AS avg_score
                        FROM fraud_events
                        WHERE {window}
                        GROUP BY fraud_category
                        ORDER BY n DESC
                        """
                    )
                )
            ).mappings().all()

            counts = {int(row["bin"]): int(row["n"]) for row in histogram_rows}
            scored = int(totals["scored"] or 0)
            flagged = int(totals["flagged"] or 0)
            return FraudBreakdownResponse(
                window_hours=ML_WINDOW_HOURS,
                threshold=FRAUD_FLAG_THRESHOLD,
                scored=scored,
                flagged=flagged,
                flagged_rate=_percentage(flagged, scored),
                avg_fraud_probability=round(float(totals["avg_prob"]), 4) if totals["avg_prob"] is not None else None,
                histogram=[
                    FraudScoreBucket(bin_start=round((i - 1) / 10.0, 1), bin_end=round(i / 10.0, 1), count=counts.get(i, 0))
                    for i in range(1, 11)
                ],
                categories=[
                    FraudCategoryItem(
                        category=str(row["fraud_category"]),
                        count=int(row["n"]),
                        avg_score=round(float(row["avg_score"] or 0.0), 4),
                    )
                    for row in category_rows
                ],
            )
        except Exception as exc:
            logger.exception("AnalyticsService.get_fraud_breakdown failed: %s", exc)
            raise

    async def get_recommendation_performance(self) -> "RecommendationPerformanceResponse":
        """What the recommender served in the ML window and how concentrated it is."""
        from app.schemas.analytics import RecommendationPerformanceResponse, RecommendedAdItem

        try:
            window = f"rl.timestamp >= NOW() - INTERVAL '{ML_WINDOW_HOURS} hours'"
            creative_join = (
                "LEFT JOIN ad_creatives acr "
                "ON ('ad_' || LPAD(acr.ad_id::text, 3, '0')) = rl.ad_id"
            )
            totals = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT COUNT(*)                          AS total,
                               AVG(rl.recommendation_score)      AS avg_score,
                               COUNT(DISTINCT rl.user_id)        AS users,
                               COUNT(DISTINCT rl.ad_id)          AS ads,
                               COUNT(DISTINCT acr.category)      AS categories
                        FROM recommendation_logs rl
                        {creative_join}
                        WHERE {window}
                        """
                    )
                )
            ).mappings().one()
            top_rows = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT rl.ad_id,
                               MIN(acr.category)                 AS category,
                               COUNT(DISTINCT rl.recommendation_id) AS n,
                               AVG(rl.recommendation_score)      AS avg_score
                        FROM recommendation_logs rl
                        {creative_join}
                        WHERE {window} AND rl.ad_id IS NOT NULL
                        GROUP BY rl.ad_id
                        ORDER BY n DESC, rl.ad_id
                        LIMIT {RECOMMENDATION_TOP_ADS}
                        """
                    )
                )
            ).mappings().all()
            distinct_total = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT COUNT(*) AS total FROM recommendation_logs rl
                        WHERE {window} AND rl.ad_id IS NOT NULL
                        """
                    )
                )
            ).scalar_one()

            total = int(distinct_total or 0)
            items = [
                RecommendedAdItem(
                    ad_id=str(row["ad_id"]),
                    category=row["category"],
                    count=int(row["n"]),
                    share=_percentage(row["n"], total),
                    avg_score=round(float(row["avg_score"] or 0.0), 4),
                )
                for row in top_rows
            ]
            return RecommendationPerformanceResponse(
                window_hours=ML_WINDOW_HOURS,
                total=total,
                avg_score=round(float(totals["avg_score"]), 4) if totals["avg_score"] is not None else None,
                distinct_users=int(totals["users"] or 0),
                distinct_ads=int(totals["ads"] or 0),
                distinct_categories=int(totals["categories"] or 0),
                top_ad_share=items[0].share if items else 0.0,
                top_ads=items,
            )
        except Exception as exc:
            logger.exception("AnalyticsService.get_recommendation_performance failed: %s", exc)
            raise

    async def get_shap_importance(self) -> "ShapImportanceResponse":
        """Global feature importance from real prediction-level SHAP rows."""
        from app.schemas.analytics import ShapFeatureItem, ShapImportanceResponse

        try:
            window = (
                f"prediction_id IS NOT NULL AND created_at >= NOW() - INTERVAL '{ML_WINDOW_HOURS} hours'"
            )
            rows = (
                await self.db.execute(
                    text(
                        f"""
                        SELECT feature_name,
                               COUNT(*)                   AS n,
                               AVG(ABS(shap_value))       AS mean_abs,
                               AVG(shap_value)            AS mean_signed,
                               SUM(ABS(shap_value))       AS total_abs
                        FROM shap_insights
                        WHERE {window}
                        GROUP BY feature_name
                        ORDER BY total_abs DESC
                        """
                    )
                )
            ).mappings().all()
            explained = (
                await self.db.execute(
                    text(f"SELECT COUNT(DISTINCT prediction_id) FROM shap_insights WHERE {window}")
                )
            ).scalar_one()

            grand_total = sum(float(row["total_abs"] or 0.0) for row in rows)
            return ShapImportanceResponse(
                window_hours=ML_WINDOW_HOURS,
                explained_predictions=int(explained or 0),
                features=[
                    ShapFeatureItem(
                        feature=str(row["feature_name"]),
                        importance_pct=_percentage(row["total_abs"], grand_total),
                        mean_abs_shap=round(float(row["mean_abs"] or 0.0), 4),
                        mean_shap=round(float(row["mean_signed"] or 0.0), 4),
                        rows=int(row["n"]),
                    )
                    for row in rows[:SHAP_TOP_FEATURES]
                ],
            )
        except Exception as exc:
            logger.exception("AnalyticsService.get_shap_importance failed: %s", exc)
            raise


    # ------------------------------------------------------------------
    # 8. User Interests
    # ------------------------------------------------------------------

    async def get_user_interests(self) -> "UserInterestResponse":
        """
        Aggregate user interest categories from the users.interests column,
        compute each category's share of total interest signal, and return
        them ordered by percentage descending.

        Expects users.interests to be a text column containing a
        comma-separated list of interest labels per user
        (e.g. 'Technology,Sports,Finance').
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    WITH exploded AS (
                        SELECT TRIM(interest) AS category
                        FROM users,
                             UNNEST(STRING_TO_ARRAY(interests, ',')) AS interest
                        WHERE interests IS NOT NULL
                          AND interests <> ''
                    ),
                    counts AS (
                        SELECT
                            category,
                            COUNT(*) AS cnt
                        FROM exploded
                        GROUP BY category
                    ),
                    totals AS (
                        SELECT SUM(cnt) AS grand_total FROM counts
                    )
                    SELECT
                        c.category,
                        ROUND(
                            (c.cnt::numeric / NULLIF(t.grand_total, 0)) * 100,
                            2
                        ) AS percentage
                    FROM counts c
                    CROSS JOIN totals t
                    ORDER BY c.cnt DESC
                    """
                )
            )
            rows = result.mappings().all()

            from app.schemas.analytics import InterestItem, UserInterestResponse

            interests = [
                InterestItem(
                    category=row["category"],
                    percentage=float(row["percentage"] or 0.0),
                )
                for row in rows
            ]

            return UserInterestResponse(interests=interests)

        except Exception as exc:
            logger.exception("AnalyticsService.get_user_interests failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 9. Conversion Funnel
    # ------------------------------------------------------------------

    async def get_conversion_funnel(self, date_range: Optional[DateRange] = None) -> "ConversionFunnelResponse":
        """
        Build the advertising conversion funnel.

        Funnel:
            Impressions -> Clicks -> Conversions -> Revenue Events

        Definitions:
            - Impressions      : Total tracked click_events.
            - Clicks           : actual_outcome = 1 (raw).
            - Conversions      : Clicks not flagged as fraud (clean clicks).
            - Revenue Events   : Clean clicks belonging to campaigns that
                                generated revenue (> 0).
        """
        try:
            range_sql, range_params = _range_filter("ce.timestamp", date_range)
            result = await self.db.execute(
                text(
                    f"""
                    SELECT
                        COUNT(*) AS impressions,
                        COUNT(*) FILTER (WHERE ce.actual_outcome = 1) AS clicks,
                        COALESCE(SUM(CASE WHEN ce.actual_outcome = 1
                                           AND NOT {_fraud_flagged_sql("ce")}
                                          THEN 1 ELSE 0 END), 0) AS conversions,
                        COALESCE(SUM(CASE WHEN ce.actual_outcome = 1
                                           AND NOT {_fraud_flagged_sql("ce")}
                                           AND ac.revenue > 0
                                          THEN 1 ELSE 0 END), 0) AS revenue_events
                    FROM click_events ce
                    LEFT JOIN ad_campaigns ac
                        ON ac.campaign_id = ce.campaign_id
                    WHERE 1 = 1 {range_sql};
                    """
                ), range_params
            )

            row = result.mappings().one_or_none()

            from app.schemas.analytics import ConversionFunnelResponse

            impressions = int(row["impressions"] or 0) if row else 0
            clicks = int(row["clicks"] or 0) if row else 0
            conversions = int(row["conversions"] or 0) if row else 0
            revenue_events = int(row["revenue_events"] or 0) if row else 0

            click_rate = round(
                (clicks / impressions) * 100 if impressions else 0,
                2,
            )

            conversion_rate = round(
                (conversions / clicks) * 100 if clicks else 0,
                2,
            )

            revenue_rate = round(
                (revenue_events / conversions) * 100 if conversions else 0,
                2,
            )

            impression_drop = round(100 - click_rate, 2)
            click_drop = round(100 - conversion_rate, 2)
            conversion_drop = round(100 - revenue_rate, 2)

            return ConversionFunnelResponse(
                impressions=impressions,
                clicks=clicks,
                conversions=conversions,
                revenue_events=revenue_events,
                click_rate=click_rate,
                conversion_rate=conversion_rate,
                revenue_rate=revenue_rate,
                impression_drop=impression_drop,
                click_drop=click_drop,
                conversion_drop=conversion_drop,
            )

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_conversion_funnel failed: %s",
                exc,
            )
            raise

    # ------------------------------------------------------------------
    # 10. Placement Performance
    # ------------------------------------------------------------------

    async def get_placement_performance(self) -> "PlacementPerformanceResponse":
        """
        Compute placement performance from placement_agent_logs.

        Since placement_agent_logs is not linked to campaigns or click events,
        performance is derived from the reinforcement learning agent's
        expected_reward and execution frequency.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    WITH placement_stats AS (
                        SELECT
                            action AS placement,
                            COUNT(*) AS impressions,
                            ROUND((AVG(expected_reward) * 100)::numeric, 2) AS ctr,
                            ROUND((SUM(expected_reward))::numeric, 2) AS revenue
                        FROM placement_agent_logs
                        GROUP BY action
                    ),
                    ranked AS (
                        SELECT
                            placement,
                            impressions,
                            ctr,
                            revenue,
                            MAX(ctr) OVER () AS best_ctr
                        FROM placement_stats
                    )

                    SELECT
                        placement,
                        impressions,
                        ctr,
                        revenue,

                        ROUND(((ctr / NULLIF(best_ctr, 0)) * 100)::numeric,
                            2
                        ) AS performance_percentage,

                        CASE
                            WHEN ctr = best_ctr THEN TRUE
                            ELSE FALSE
                        END AS is_best

                    FROM ranked

                    ORDER BY ctr DESC;
                    """
                )
            )

            rows = result.mappings().all()

            from app.schemas.analytics import (
                PlacementPerformanceItem,
                PlacementPerformanceResponse,
            )

            placements = [
                PlacementPerformanceItem(
                    placement=row["placement"],
                    impressions=int(row["impressions"] or 0),
                    ctr=float(row["ctr"] or 0),
                    revenue=float(row["revenue"] or 0),
                    performance_percentage=float(
                        row["performance_percentage"] or 0
                    ),
                    is_best=bool(row["is_best"]),
                )
                for row in rows
            ]

            return PlacementPerformanceResponse(
                placements=placements
            )

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_placement_performance failed: %s",
                exc,
            )
            raise
    # ------------------------------------------------------------------
    # 11. Fraud Monitor
    # ------------------------------------------------------------------

    async def get_fraud_monitor(self) -> "FraudMonitorResponse":
        """
        Return a real-time fraud monitoring snapshot combining aggregate
        counters (blocked / flagged / clean today) with the latest 20
        fraud event records ordered by timestamp descending.

        TODO (Redis): maintain a sorted set keyed by timestamp for O(1)
        retrieval of the latest N events at high ingestion rates.
        TODO (Kafka): consume from the fraud-events topic instead of
        polling the DB on every request.
        """
        try:
            now_utc = datetime.utcnow()
            today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

            # Aggregate counters — single scan of today's rows
            agg_result = await self.db.execute(
                text(
                    """
                    SELECT
                        COUNT(*) FILTER (WHERE status = 'Blocked')       AS blocked_today,
                        COUNT(*) FILTER (WHERE status = 'Investigating') AS flagged,
                        COUNT(*) FILTER (WHERE status = 'Pending')       AS clean
                    FROM fraud_events
                    WHERE timestamp >= :today_start
                    """
                ),
                {"today_start": today_start},
            )
            agg_row = agg_result.mappings().one_or_none()
            blocked_today = int(agg_row["blocked_today"] or 0) if agg_row else 0
            flagged       = int(agg_row["flagged"]       or 0) if agg_row else 0
            clean         = int(agg_row["clean"]         or 0) if agg_row else 0

            # Latest fraud events feed
            events_result = await self.db.execute(
                text(
                    """
                    SELECT
                        timestamp,
                        ip_address,
                        fraud_score,
                        fraud_category,
                        status       AS action,
                        severity
                    FROM fraud_events
                    ORDER BY timestamp DESC
                    LIMIT :limit
                    """
                ),
                {"limit": FRAUD_LIMIT},
            )
            event_rows = events_result.mappings().all()

            from app.schemas.analytics import FraudEventItem, FraudMonitorResponse

            events = [
                FraudEventItem(
                    timestamp=row["timestamp"],
                    ip_address=row["ip_address"],
                    fraud_score=float(row["fraud_score"] or 0.0),
                    category=row["fraud_category"],
                    action=row["action"],
                    severity=row["severity"],
                )
                for row in event_rows
            ]

            return FraudMonitorResponse(
                blocked_today=blocked_today,
                flagged=flagged,
                clean=clean,
                events=events,
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_fraud_monitor failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 12. Campaign Performance
    # ------------------------------------------------------------------

    async def get_campaign_performance(self, date_range: Optional[DateRange] = None) -> "CampaignPerformanceResponse":
        """
        Return per-campaign performance aggregates by joining ad_campaigns
        with click_events and fraud_events, computing fraud-filtered click
        counts, effective CTR on clean clicks, spend, and ROAS.
        """
        try:
            range_sql, range_params = _range_filter("ce.timestamp", date_range)
            result = await self.db.execute(
                text(
                    f"""
                    WITH click_stats AS (
                        SELECT
                            ce.campaign_id,
                            COUNT(*) FILTER (WHERE ce.clicked)     AS raw_clicks,
                            COALESCE(SUM(CASE WHEN ce.clicked AND {_fraud_flagged_sql("ce")}
                                              THEN 1 ELSE 0 END), 0) AS fraud_filtered,
                            COUNT(*) FILTER (WHERE NOT ce.clicked) AS impressions
                        FROM click_events ce
                        WHERE 1 = 1 {range_sql}
                        GROUP BY ce.campaign_id
                    )
                    SELECT
                        ac.campaign_name,
                        COALESCE(ac.advertiser_id, 'Unknown')     AS advertiser,
                        COALESCE(cs.raw_clicks, 0)                AS raw_clicks,
                        COALESCE(cs.fraud_filtered, 0)            AS fraud_filtered,
                        COALESCE(cs.impressions, 0)               AS impressions,
                        COALESCE(ac.spend, 0)                     AS spend,
                        COALESCE(ac.revenue, 0)                   AS revenue,
                        UPPER(ac.status)                          AS status
                    FROM ad_campaigns ac
                    LEFT JOIN click_stats cs ON cs.campaign_id = ac.campaign_id
                    ORDER BY ac.spend DESC
                    LIMIT 10
                    """
                ), range_params
            )
            rows = result.mappings().all()

            from app.schemas.analytics import CampaignPerformanceItem, CampaignPerformanceResponse

            campaigns = []
            for row in rows:
                raw_clicks     = int(row["raw_clicks"]     or 0)
                fraud_filtered = int(row["fraud_filtered"] or 0)
                clean_clicks   = max(raw_clicks - fraud_filtered, 0)
                spend          = float(row["spend"]   or 0.0)
                revenue        = float(row["revenue"] or 0.0)

                # Effective CTR: clean (non-fraud) clicks / impressions
                effective_ctr = _percentage(clean_clicks, row["impressions"])
                roas = round(revenue / spend, 2) if spend > 0 else 0.0

                campaigns.append(
                    CampaignPerformanceItem(
                        campaign_name=row["campaign_name"],
                        advertiser=row["advertiser"],
                        raw_clicks=raw_clicks,
                        fraud_filtered=fraud_filtered,
                        effective_ctr=effective_ctr,
                        spend=round(spend, 2),
                        roas=roas,
                        status=row["status"],
                    )
                )

            return CampaignPerformanceResponse(campaigns=campaigns)

        except Exception as exc:
            logger.exception("AnalyticsService.get_campaign_performance failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 13. Analytics Terminal
    # ------------------------------------------------------------------

    async def get_terminal_logs(self) -> "AnalyticsTerminalResponse":
        """
        Assemble the latest AI system terminal log entries from:

        • ml_prediction_logs
        • fraud_events
        • infrastructure_metrics

        and return the newest entries first.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    WITH unified_logs AS (

                        ----------------------------------------------------
                        -- ML Prediction Logs
                        ----------------------------------------------------
                        SELECT
                            timestamp,

                            CONCAT(
                                'ML inference completed | Model: ',
                                model_version,
                                ' | Latency: ',
                                ROUND(inference_latency_ms::numeric, 1),
                                ' ms | Click Probability: ',
                                ROUND(click_probability::numeric * 100, 2),
                                '%'
                            ) AS message,

                            'ML' AS type,

                            CASE
                                WHEN inference_latency_ms > 200 THEN 'WARNING'
                                ELSE 'SUCCESS'
                            END AS status

                        FROM ml_prediction_logs

                        UNION ALL

                        ----------------------------------------------------
                        -- Fraud Events
                        ----------------------------------------------------
                        SELECT
                            timestamp,

                            CONCAT(
                                'Fraud detected | Category: ',
                                fraud_category,
                                ' | Score: ',
                                ROUND(fraud_score::numeric, 3),
                                ' | Status: ',
                                status
                            ) AS message,

                            'Fraud' AS type,

                            CASE
                                WHEN severity IN ('Critical', 'High') THEN 'ERROR'
                                WHEN severity = 'Medium' THEN 'WARNING'
                                ELSE 'INFO'
                            END AS status

                        FROM fraud_events

                        UNION ALL

                        ----------------------------------------------------
                        -- Infrastructure Metrics
                        ----------------------------------------------------
                        SELECT
                            heartbeat_timestamp AS timestamp,

                            CONCAT(
                                service_name,
                                ' | Status: ',
                                status,
                                ' | Latency: ',
                                ROUND(latency_ms::numeric, 2),
                                ' ms | Uptime: ',
                                ROUND(uptime::numeric, 2),
                                '%'
                            ) AS message,

                            'Infra' AS type,

                            CASE
                                WHEN status = 'DOWN' THEN 'ERROR'
                                WHEN latency_ms > 200 THEN 'WARNING'
                                ELSE 'SUCCESS'
                            END AS status

                        FROM infrastructure_metrics

                    )

                    SELECT
                        timestamp,
                        message,
                        type,
                        status
                    FROM unified_logs
                    ORDER BY timestamp DESC
                    LIMIT :limit
                    """
                ),
                {"limit": TERMINAL_LIMIT},
            )

            rows = result.mappings().all()

            from app.schemas.analytics import (
                AnalyticsTerminalResponse,
                TerminalLogItem,
            )

            logs = [
                TerminalLogItem(
                    timestamp=row["timestamp"],
                    message=row["message"],
                    type=row["type"],
                    status=row["status"],
                )
                for row in rows
            ]

            return AnalyticsTerminalResponse(
                logs=logs
            )

        except Exception as exc:
            logger.exception(
                "AnalyticsService.get_terminal_logs failed: %s",
                exc,
            )
            raise

    # ------------------------------------------------------------------
    # 14. Reports
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Phase E: period comparison and scheduled exports
    # ------------------------------------------------------------------

    async def _period_metrics(self, date_range: DateRange) -> Dict[str, Optional[float]]:
        """The KPIs shown in the comparison, computed from real rows inside ``date_range``."""
        params = {"range_start": date_range.start, "range_end": date_range.end}
        clicks = (
            await self.db.execute(
                text(
                    f"""
                    SELECT COUNT(*) FILTER (WHERE ce.clicked)                      AS raw_clicks,
                           COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                             THEN 1 ELSE 0 END), 0)                AS effective_clicks,
                           COUNT(*) FILTER (WHERE NOT ce.clicked)                  AS impressions,
                           AVG(ce.predicted_ctr)                                   AS predicted
                    FROM click_events ce
                    WHERE ce.timestamp >= CAST(:range_start AS TIMESTAMPTZ) AND ce.timestamp < CAST(:range_end AS TIMESTAMPTZ)
                    """
                ),
                params,
            )
        ).mappings().one()
        scored = (
            await self.db.execute(
                text(
                    f"""
                    SELECT COUNT(*)                                                           AS scored,
                           COUNT(*) FILTER (WHERE fraud_probability >= {FRAUD_FLAG_THRESHOLD}) AS flagged,
                           AVG(fraud_probability)                                             AS avg_fraud,
                           AVG(inference_latency_ms)                                          AS avg_latency,
                           AVG(recommendation_score)                                          AS avg_recommendation
                    FROM ml_prediction_logs
                    WHERE timestamp >= CAST(:range_start AS TIMESTAMPTZ) AND timestamp < CAST(:range_end AS TIMESTAMPTZ)
                    """
                ),
                params,
            )
        ).mappings().one()

        def _num(value: Any) -> Optional[float]:
            return float(value) if value is not None else None

        has_scores = int(scored["scored"] or 0) > 0
        return {
            "impressions": float(clicks["impressions"] or 0),
            "clicks": float(clicks["raw_clicks"] or 0),
            "effective_ctr": _percentage(clicks["effective_clicks"], clicks["impressions"]),
            "raw_ctr": _percentage(clicks["raw_clicks"], clicks["impressions"]),
            "predicted_ctr": round(float(clicks["predicted"]) * 100.0, 2) if clicks["predicted"] is not None else None,
            "scored": float(scored["scored"] or 0),
            "flagged_rate": _percentage(scored["flagged"], scored["scored"]) if has_scores else None,
            "avg_fraud": round(float(scored["avg_fraud"]), 4) if scored["avg_fraud"] is not None else None,
            "avg_latency": round(float(scored["avg_latency"]), 2) if scored["avg_latency"] is not None else None,
            "avg_recommendation": round(float(scored["avg_recommendation"]), 4)
            if scored["avg_recommendation"] is not None
            else None,
        }

    async def get_comparison(self, period_a: DateRange, period_b: DateRange) -> "ComparisonResponse":
        """Compare real KPIs between two periods (``change`` is period A minus period B)."""
        from app.schemas.analytics import ComparisonMetric, ComparisonPeriod, ComparisonResponse

        try:
            a = await self._period_metrics(period_a)
            b = await self._period_metrics(period_b)
            definitions = (
                ("impressions", "Impressions", "count", None),
                ("clicks", "Clicks (raw)", "count", None),
                ("effective_ctr", "CTR (fraud-filtered)", "%", True),
                ("raw_ctr", "CTR (raw)", "%", None),
                ("predicted_ctr", "Predicted CTR", "%", None),
                ("scored", "Scored events", "count", None),
                ("flagged_rate", "Fraud-flagged share", "%", False),
                ("avg_fraud", "Avg fraud probability", "score", False),
                ("avg_latency", "Avg inference latency", "ms", False),
                ("avg_recommendation", "Avg recommendation score", "score", True),
            )
            metrics = []
            for key, label, unit, higher_is_better in definitions:
                value_a, value_b = a[key], b[key]
                change = round(value_a - value_b, 4) if value_a is not None and value_b is not None else None
                change_pct = (
                    round((value_a - value_b) / value_b * 100.0, 2)
                    if change is not None and value_b not in (None, 0)
                    else None
                )
                metrics.append(
                    ComparisonMetric(
                        key=key,
                        label=label,
                        unit=unit,
                        period_a=value_a,
                        period_b=value_b,
                        change=change,
                        change_pct=change_pct,
                        higher_is_better=higher_is_better,
                    )
                )
            return ComparisonResponse(
                period_a=ComparisonPeriod(start=period_a.start.isoformat(), end=period_a.end.isoformat()),
                period_b=ComparisonPeriod(start=period_b.start.isoformat(), end=period_b.end.isoformat()),
                metrics=metrics,
            )
        except Exception as exc:
            logger.exception("AnalyticsService.get_comparison failed: %s", exc)
            raise

    async def create_scheduled_export(self, email: str, day: str, export_format: str) -> "ScheduleExportResponse":
        """Save a weekly export schedule. Delivery itself needs a mail sender, which is not part of
        this project, so this records the schedule and when it is next due."""
        from app.schemas.analytics import ScheduleExportResponse

        weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        now = datetime.now(timezone.utc)
        days_ahead = (weekdays.index(day) - now.weekday()) % 7
        next_run = (now + timedelta(days=days_ahead)).replace(hour=9, minute=0, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=7)
        name = f"Weekly analytics export ({export_format})"
        frequency = f"Weekly on {day}"
        try:
            row = (
                await self.db.execute(
                    text(
                        """
                        INSERT INTO scheduled_reports
                            (name, frequency, next_run, enabled, created_at,
                             recipient_email, export_format, day_of_week)
                        VALUES (:name, :frequency, CAST(:next_run AS TIMESTAMPTZ), TRUE, NOW(), :email, :format, :day)
                        RETURNING schedule_id, enabled
                        """
                    ),
                    {"name": name, "frequency": frequency, "next_run": next_run,
                     "email": email, "format": export_format, "day": day},
                )
            ).mappings().one()
            await self.db.commit()
            return ScheduleExportResponse(
                schedule_id=int(row["schedule_id"]),
                name=name,
                frequency=frequency,
                next_run=next_run,
                recipient_email=email,
                export_format=export_format,
                enabled=bool(row["enabled"]),
            )
        except Exception as exc:
            await self.db.rollback()
            logger.exception("AnalyticsService.create_scheduled_export failed: %s", exc)
            raise

    async def get_reports(self) -> "List[ReportResponse]":
        """Return the latest 6 generated analytics reports, newest first."""
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT report_id, title, report_type, pages, size_mb,
                           file_path, created_at
                    FROM reports
                    ORDER BY created_at DESC
                    LIMIT 6
                    """
                )
            )
            rows = result.mappings().all()

            from app.schemas.analytics import ReportResponse

            return [
                ReportResponse(
                    report_id=int(row["report_id"]),
                    title=row["title"],
                    report_type=row["report_type"],
                    pages=int(row["pages"]),
                    size_mb=float(row["size_mb"]),
                    file_path=row["file_path"],
                    created_at=row["created_at"],
                )
                for row in rows
            ]

        except Exception as exc:
            logger.exception("AnalyticsService.get_reports failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 15. Scheduled Reports
    # ------------------------------------------------------------------

    async def get_scheduled_reports(self) -> "List[ScheduledReportResponse]":
        """
        Return all scheduled report definitions ordered by next_run
        ascending so the most imminent schedules appear first.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT schedule_id, name, frequency, next_run, enabled, created_at
                    FROM scheduled_reports
                    ORDER BY next_run ASC
                    LIMIT 8
                    """
                )
            )
            rows = result.mappings().all()

            from app.schemas.analytics import ScheduledReportResponse

            return [
                ScheduledReportResponse(
                    schedule_id=int(row["schedule_id"]),
                    name=row["name"],
                    frequency=row["frequency"],
                    next_run=row["next_run"],
                    enabled=bool(row["enabled"]),
                    created_at=row["created_at"],
                )
                for row in rows
            ]

        except Exception as exc:
            logger.exception("AnalyticsService.get_scheduled_reports failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # WebSocket helper — Live KPI update
    # ------------------------------------------------------------------

    async def get_live_update(self) -> "AnalyticsLiveUpdate":
        """
        Lightweight KPI snapshot for the /ws/analytics/live push channel.

        Reuses the overview query but returns only the fields required by
        the WebSocket banner to minimise payload size on high-frequency ticks.
        """
        try:
            now_utc = datetime.utcnow()
            today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            window_start = now_utc - timedelta(minutes=ACTIVE_USER_WINDOW_MINUTES)
            one_minute_ago = now_utc - timedelta(minutes=EVENTS_PER_SECOND_WINDOW_MINUTES)

            result = await self.db.execute(
                text(
                    f"""
                    SELECT
                        (
                            SELECT COUNT(DISTINCT user_id)
                            FROM click_events
                            WHERE timestamp >= :window_start
                        ) AS active_users,
                        (
                            SELECT COUNT(*)
                            FROM click_events
                            WHERE timestamp >= :one_minute_ago
                        ) AS events_last_minute,
                        (
                            SELECT ROUND((AVG(inference_latency_ms))::numeric, 2)
                            FROM ml_prediction_logs
                            WHERE timestamp >= :today_start
                        ) AS avg_latency,
                        (
                            SELECT ROUND(
                                COUNT(*) FILTER (WHERE fraud_probability >= {FRAUD_FLAG_THRESHOLD})::numeric
                                / NULLIF(COUNT(*), 0) * 100,
                                2
                            )
                            FROM ml_prediction_logs
                            WHERE timestamp >= :today_start
                        ) AS fraud_rate,
                        (
                            SELECT ROUND(
                                COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                                  THEN 1 ELSE 0 END), 0)::numeric
                                / NULLIF(COUNT(*) FILTER (WHERE NOT ce.clicked), 0) * 100,
                                2
                            )
                            FROM click_events ce
                            WHERE ce.timestamp >= :today_start
                        ) AS current_ctr,
                        (
                            SELECT ROUND(
                                COUNT(*) FILTER (WHERE ce.clicked)::numeric
                                / NULLIF(COUNT(*) FILTER (WHERE NOT ce.clicked), 0) * 100,
                                2
                            )
                            FROM click_events ce
                            WHERE ce.timestamp >= :today_start
                        ) AS raw_ctr,
                        (
                            SELECT ROUND(AVG(predicted_ctr)::numeric * 100, 2)
                            FROM click_events
                            WHERE timestamp >= :today_start
                        ) AS predicted_ctr
                    """
                ),
                {
                    "window_start": window_start,
                    "one_minute_ago": one_minute_ago,
                    "today_start": today_start,
                },
            )
            row = result.mappings().one_or_none()

            from app.schemas.analytics import AnalyticsLiveUpdate

            return AnalyticsLiveUpdate(
                active_users=int(row["active_users"] or 0) if row else 0,
                events_per_second=round(float(row["events_last_minute"] or 0) / 60.0, 2) if row else 0.0,
                avg_bid_latency=float(row["avg_latency"] or 0.0) if row else 0.0,
                fraud_rate=float(row["fraud_rate"] or 0.0) if row else 0.0,
                current_ctr=float(row["current_ctr"] or 0.0) if row else 0.0,
                raw_ctr=float(row["raw_ctr"] or 0.0) if row else 0.0,
                predicted_ctr=float(row["predicted_ctr"]) if row and row["predicted_ctr"] is not None else None,
                timestamp=now_utc.isoformat(),
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_live_update failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # WebSocket helper — full page snapshot
    # ------------------------------------------------------------------

    async def get_live_snapshot(self, date_range: Optional[DateRange] = None) -> "AnalyticsLiveSnapshot":
        """Build every section the Analytics page shows, for one /ws/analytics/live frame.

        Sections run one after another on this service's session. If one query fails the
        transaction is rolled back so the remaining sections still run, and the failed section
        is sent as null.
        """
        from app.schemas.analytics import AnalyticsLiveSnapshot

        sections = (
            ("overview", self.get_overview),
            ("ctr_trend", self.get_ctr_trend),
            ("click_distribution", lambda: self.get_click_distribution(date_range)),
            ("engagement", lambda: self.get_engagement(date_range)),
            ("device_split", self.get_device_split),
            ("top_ads", lambda: self.get_top_ads(date_range)),
            ("ai_growth", self.get_ai_growth_prediction),
            ("user_interests", self.get_user_interests),
            ("conversion_funnel", lambda: self.get_conversion_funnel(date_range)),
            ("placement_performance", self.get_placement_performance),
            ("fraud_monitor", self.get_fraud_monitor),
            ("campaign_performance", lambda: self.get_campaign_performance(date_range)),
            ("terminal_logs", self.get_terminal_logs),
            ("model_performance", self.get_model_performance),
            ("fraud_breakdown", self.get_fraud_breakdown),
            ("recommendation_performance", self.get_recommendation_performance),
            ("shap_importance", self.get_shap_importance),
        )
        # The Dashboard already computes model health, the ad decision and the opportunity
        # radar from the same tables; reuse it so both pages always agree.
        from app.services.dashboard_service import DashboardService

        dashboard = DashboardService(self.db)
        sections += (
            ("model_intelligence", dashboard.get_model_intelligence),
            ("ai_ad_decision", dashboard.get_ai_ad_decision),
            ("campaign_opportunities", dashboard.get_campaign_opportunities),
        )
        values: Dict[str, Any] = {}
        for key, loader in sections:
            try:
                values[key] = await loader()
            except Exception as exc:
                logger.warning("get_live_snapshot: section %s failed: %s", key, exc)
                await self.db.rollback()
                values[key] = None
        return AnalyticsLiveSnapshot(timestamp=datetime.utcnow().isoformat(), **values)

    # ------------------------------------------------------------------
    # WebSocket helper — CTR chart tick
    # ------------------------------------------------------------------

    async def get_ctr_update(self) -> "CTRUpdate":
        """
        Single latest CTR data point for the /ws/analytics/ctr push channel.

        Computes the average predicted_ctr over the last 60 seconds and
        the total event count for that window. Appended client-side to the
        live CTR trend chart on each push tick.
        """
        try:
            now_utc = datetime.utcnow()
            one_minute_ago = now_utc - timedelta(minutes=EVENTS_PER_SECOND_WINDOW_MINUTES)

            result = await self.db.execute(
                text(
                    f"""
                    SELECT
                        COUNT(*) FILTER (WHERE ce.clicked)       AS raw_clicks,
                        COALESCE(SUM(CASE WHEN ce.clicked AND NOT {_fraud_flagged_sql("ce")}
                                          THEN 1 ELSE 0 END), 0) AS effective_clicks,
                        COUNT(*) FILTER (WHERE NOT ce.clicked)   AS impressions,
                        AVG(ce.predicted_ctr)                    AS predicted,
                        COUNT(*)                                 AS events
                    FROM click_events ce
                    WHERE ce.timestamp >= :one_minute_ago
                    """
                ),
                {"one_minute_ago": one_minute_ago},
            )
            row = result.mappings().one_or_none()

            from app.schemas.analytics import CTRUpdate

            return CTRUpdate(
                timestamp=now_utc.strftime("%H:%M:%S"),
                ctr=_percentage(row["effective_clicks"], row["impressions"]) if row else 0.0,
                predicted_ctr=(
                    round(float(row["predicted"]) * 100.0, 2) if row and row["predicted"] is not None else None
                ),
                raw_ctr=_percentage(row["raw_clicks"], row["impressions"]) if row else 0.0,
                events=int(row["events"] or 0) if row else 0,
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_ctr_update failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # WebSocket helper — Latest fraud event
    # ------------------------------------------------------------------

    async def get_latest_fraud(self) -> "FraudMonitorUpdate":
        """
        Return the most recent single fraud event for the
        /ws/analytics/fraud-monitor push channel.

        Returns a safe default event when no fraud events exist so the
        WebSocket handler can continue sending heartbeat payloads.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT
                        timestamp,
                        ip_address,
                        fraud_score,
                        fraud_category,
                        status AS action
                    FROM fraud_events
                    ORDER BY timestamp DESC
                    LIMIT 1
                    """
                )
            )
            row = result.mappings().one_or_none()

            from app.schemas.analytics import FraudMonitorUpdate

            if not row:
                now_utc = datetime.utcnow()
                return FraudMonitorUpdate(
                    timestamp=now_utc,
                    ip_address="",
                    fraud_score=0.0,
                    category="",
                    action="No events",
                )

            return FraudMonitorUpdate(
                timestamp=row["timestamp"],
                ip_address=row["ip_address"],
                fraud_score=float(row["fraud_score"] or 0.0),
                category=row["fraud_category"],
                action=row["action"],
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_latest_fraud failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # WebSocket helper — Latest terminal log entry
    # ------------------------------------------------------------------

    async def get_latest_terminal_log(self) -> "TerminalLogUpdate":
        """
        Return the single most recent AI pipeline log entry for the
        /ws/analytics/terminal push channel.

        Queries ml_prediction_logs exclusively for the lowest-latency
        single-row read; the full UNION ALL is reserved for the REST
        endpoint which can afford the heavier query.

        Returns a safe informational heartbeat when no log entries exist.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT
                        timestamp,
                        CONCAT(
                            'ML inference — model: ',
                            model_version,
                            ' | latency: ',
                            ROUND((inference_latency_ms)::numeric, 1),
                            ' ms | CTR: ',
                            ROUND((click_probability * 100)::numeric, 2),
                            '%'
                        ) AS message,
                        'ML'                           AS type,
                        CASE
                            WHEN inference_latency_ms > 200 THEN 'WARNING'
                            ELSE 'SUCCESS'
                        END                            AS status
                    FROM ml_prediction_logs
                    ORDER BY timestamp DESC
                    LIMIT 1
                    """
                )
            )
            row = result.mappings().one_or_none()

            from app.schemas.analytics import TerminalLogUpdate

            if not row:
                now_utc = datetime.utcnow()
                return TerminalLogUpdate(
                    timestamp=now_utc,
                    message="Waiting for live analytics events...",
                    type="INFO",
                    status="INFO",
                )

            return TerminalLogUpdate(
                timestamp=row["timestamp"],
                message=row["message"],
                type=row["type"],
                status=row["status"],
            )

        except Exception as exc:
            logger.exception("AnalyticsService.get_latest_terminal_log failed: %s", exc)
            raise




# ---------------------------------------------------------------------------
# Redis response cache policy (cache-aside, see app/core/cache.py)
# ---------------------------------------------------------------------------
# method name -> seconds the result is reused before it is re-read from Neon.
# Because get_live_snapshot() calls these methods, the /ws/analytics/live push
# loop benefits automatically: many open dashboards share one database read.
# NOT cached on purpose:
#   get_fraud_monitor / get_latest_fraud  - contain IP addresses, alert-style data
#   get_terminal_logs / get_latest_*      - live log / tick feeds
#   get_reports / get_scheduled_reports   - must show a new schedule immediately
#   create_scheduled_export               - a write
apply_cache(
    AnalyticsService,
    namespace="analytics",
    schema_module="app.schemas.analytics",   # resolves quoted return types
    ttls={
        "get_ctr_trend": 5,
        "get_overview": 10,
        "get_click_distribution": 30,
        "get_engagement": 30,
        "get_device_split": 30,
        "get_top_ads": 30,
        "get_fraud_breakdown": 30,
        "get_conversion_funnel": 30,
        "get_campaign_performance": 30,
        "get_ai_growth_prediction": 60,
        "get_model_performance": 60,
        "get_recommendation_performance": 60,
        "get_user_interests": 60,
        "get_placement_performance": 60,
        "get_comparison": 60,
        "get_shap_importance": 120,
    },
)