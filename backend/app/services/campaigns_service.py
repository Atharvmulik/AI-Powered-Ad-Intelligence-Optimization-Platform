"""
CampaignsService — Service layer for the Campaigns module.

All database access is encapsulated here. The API layer never touches SQLAlchemy
directly; it only calls these methods through dependency injection.

Design principles:
  - Async-first (AsyncSession / asyncpg)
  - Single-responsibility per method
  - Typed return values matching Pydantic schemas
  - Graceful error handling with structured logging
  - Future-ready comments for Redis caching and Kafka event publishing
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.campaigns import (
    CampaignCardResponse,
    CampaignChartUpdate,
    CampaignIntelligenceResponse,
    CampaignLiveUpdate,
    CampaignModelInsightItem,
    CampaignModelInsightsResponse,
    CTRModelInsight,
    ChartDataPoint,
    FraudFeedItemResponse,
    FraudFeedResponse,
    FraudFeedUpdate,
    FraudModelInsight,
    FraudSummaryResponse,
    LatencyInsight,
    LiveOverviewResponse,
    PlacementAgentResponse,
    PlacementLogResponse,
    RecommendationInsight,
    ReportResponse,
    SHAPCampaignResponse,
    SHAPFeatureResponse,
    ScheduledReportResponse,
    TopAdResponse,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ACTIVE_USER_WINDOW_MINUTES: int = 15
CHART_BUCKET_COUNT: int = 20
TOP_ADS_LIMIT: int = 10
FRAUD_FEED_LIMIT: int = 20
PLACEMENT_LOG_LIMIT: int = 3

# Fraud attribution — same threshold DashboardService uses to flag a user
FRAUD_SCORE_THRESHOLD: float = 0.5
FRAUD_CRITICAL_THRESHOLD: float = 0.9
# Ads with fewer impressions than this rank after well-sampled ads
MIN_IMPRESSIONS_FOR_RANKING: int = 5
# Live SHAP: how far back to aggregate model attributions, and how much to show
SHAP_LIVE_LOOKBACK_HOURS: int = 24
SHAP_CAMPAIGN_LIMIT: int = 6
SHAP_FEATURES_PER_CAMPAIGN: int = 8
# Fraud risk label bands (share of a campaign's clicks that are fraud-flagged)
FRAUD_RISK_MEDIUM_PCT: float = 15.0
FRAUD_RISK_HIGH_PCT: float = 25.0
# Fraud summary: event bands follow the pipeline's own thresholds
FRAUD_BLOCK_THRESHOLD: float = 0.80          # fraud_events.status = 'Blocked' at or above this
FRAUD_SUMMARY_WINDOW_HOURS: int = 24
ASSUMED_CPC_USD: float = 0.50                # budget-saved estimate: blocked clicks x this CPC
# Offline evaluation output (see tests/ note): {"precision": 0.93, "recall": 0.88}
OFFLINE_FRAUD_METRICS_PATH: Path = (
    Path(__file__).resolve().parents[2] / "ml" / "reports" / "fraud_metrics.json"
)
# Model-insights live window (matches the Dashboard's 15-minute window)
MODEL_INSIGHT_WINDOW_MINUTES: int = 15

# Channel / bid strategy lookup — extend or persist in DB as needed
CHANNEL_MAP: Dict[str, str] = {
    "1": "Meta Ads",
    "2": "Google DV360",
    "3": "The Trade Desk",
    "4": "Amazon DSP",
}
BID_STRATEGY_MAP: Dict[str, str] = {
    "1": "Target ROAS",
    "2": "Target CPA",
    "3": "Maximize Clicks",
    "4": "Maximize Conversions",
}


# ---------------------------------------------------------------------------
# Service class
# ---------------------------------------------------------------------------


class CampaignsService:
    """
    All campaign-related database operations.

    Instantiated per-request via FastAPI dependency injection, receiving an
    AsyncSession that is managed (committed / rolled back) by the caller.

    Future extensions:
      - Inject a Redis client for hot-path caching (live_overview, fraud_feed)
      - Inject a Kafka producer to publish enriched campaign events downstream
    """

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # 1. Live Overview
    # ------------------------------------------------------------------

    async def get_live_overview(self) -> LiveOverviewResponse:
        """
        Compute real-time platform KPIs from click_events, fraud_events,
        ml_prediction_logs, and users tables.

        TODO (Redis): cache result for 5 s to reduce DB read pressure at scale.
        """
        try:
            # All time windows are computed inside Postgres (NOW() / date_trunc), never
            # passed as Python datetimes: the timestamp columns may be `timestamp` or
            # `timestamptz` depending on how the schema was created, and asyncpg rejects
            # the wrong kind of datetime for either one.

            # Events per second — count clicks in the last minute / 60
            eps_result = await self.db.execute(
                text(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM click_events
                    WHERE timestamp >= NOW() - INTERVAL '1 minute'
                    """
                )
            )
            eps_row = eps_result.mappings().one_or_none()
            events_last_minute = float(eps_row["cnt"] if eps_row else 0)
            events_per_second = round(events_last_minute / 60.0, 2)

            # Active users — distinct user_id in click_events in last 15 min
            au_result = await self.db.execute(
                text(
                    """
                    SELECT COUNT(DISTINCT user_id) AS cnt
                    FROM click_events
                    WHERE timestamp >= NOW() - make_interval(mins => :minutes)
                    """
                ),
                {"minutes": ACTIVE_USER_WINDOW_MINUTES},
            )
            au_row = au_result.mappings().one_or_none()
            active_users = int(au_row["cnt"] if au_row else 0)

            # Fraud blocked today
            fb_result = await self.db.execute(
                text(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM fraud_events
                    WHERE status = 'Blocked'
                      AND timestamp >= NOW() - INTERVAL '24 hours'
                    """
                )
            )
            fb_row = fb_result.mappings().one_or_none()
            fraud_blocked_today = int(fb_row["cnt"] if fb_row else 0)

            # Average ML inference latency — same 15-minute window as the Model Intelligence
            # panel, so the two numbers agree (a since-midnight mean is dominated by old outliers).
            lat_result = await self.db.execute(
                text(
                    """
                    SELECT AVG(inference_latency_ms) AS avg_lat
                    FROM ml_prediction_logs
                    WHERE timestamp >= NOW() - make_interval(mins => :minutes)
                    """
                ),
                {"minutes": MODEL_INSIGHT_WINDOW_MINUTES},
            )
            lat_row = lat_result.mappings().one_or_none()
            avg_latency_ms = round(float(lat_row["avg_lat"] or 0.0), 2)

            # Chart data — last 20 one-minute buckets (observed CTR + predicted CTR)
            chart_result = await self.db.execute(
                text(
                    """
                    WITH buckets AS (
                        SELECT
                            date_trunc('minute', timestamp) AS bucket,
                            COUNT(*) AS events,
                            SUM(CASE WHEN clicked IS TRUE  THEN 1 ELSE 0 END) AS clicks,
                            SUM(CASE WHEN clicked IS FALSE THEN 1 ELSE 0 END) AS impressions,
                            AVG(predicted_ctr) AS avg_ctr
                        FROM click_events
                        WHERE timestamp >= NOW() - INTERVAL '20 minutes'
                        GROUP BY bucket
                        ORDER BY bucket DESC
                        LIMIT :limit
                    )
                    SELECT
                        b.bucket,
                        b.events,
                        b.clicks,
                        b.impressions,
                        COALESCE(b.avg_ctr, 0) AS avg_ctr,
                        COALESCE(f.fraud_cnt, 0) AS fraud_cnt
                    FROM buckets b
                    LEFT JOIN (
                        SELECT
                            date_trunc('minute', timestamp) AS bucket,
                            COUNT(*) AS fraud_cnt
                        FROM fraud_events
                        WHERE timestamp >= NOW() - INTERVAL '20 minutes'
                        GROUP BY bucket
                    ) f ON f.bucket = b.bucket
                    ORDER BY b.bucket ASC
                    """
                ),
                {"limit": CHART_BUCKET_COUNT},
            )
            chart_rows = chart_result.mappings().all()

            chart_data: List[ChartDataPoint] = []
            for row in chart_rows:
                total = max(int(row["events"]), 1)
                fraud_cnt = int(row["fraud_cnt"])
                impressions = int(row["impressions"] or 0)
                clicks = int(row["clicks"] or 0)
                chart_data.append(
                    ChartDataPoint(
                        time=row["bucket"].strftime("%H:%M:%S"),
                        ctr=round(clicks / impressions * 100, 2) if impressions > 0 else None,
                        fraud_rate=round((fraud_cnt / total) * 100, 2),
                        events=total,
                        predicted_ctr=round(float(row["avg_ctr"]) * 100, 2),
                    )
                )

            return LiveOverviewResponse(
                events_per_second=events_per_second,
                active_users=active_users,
                fraud_blocked_today=fraud_blocked_today,
                avg_latency_ms=avg_latency_ms,
                chart_data=chart_data,
            )

        except Exception as exc:
            logger.exception("CampaignsService.get_live_overview failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 2. Campaign Intelligence
    # ------------------------------------------------------------------

    async def get_campaign_intelligence(self) -> CampaignIntelligenceResponse:
        """
        Per-campaign KPIs built from the same signals the Dashboard uses.

        - ``click_events.clicked`` False = impression, True = click, so CTR is
          clicks / impressions (not a row count).
        - Fraud attribution is per event: ``fraud_events`` has no FK to
          ``click_events`` (their ``event_id`` columns are unrelated
          auto-increment keys), but the pipeline writes both rows with the same
          ``user_id`` and ``timestamp``, so a click is fraud-flagged only when a
          fraud event with score >= FRAUD_SCORE_THRESHOLD shares both. (Matching
          on ``user_id`` alone over all time flags nearly every click, because
          repeat users eventually collect a fraud event.)
        - ``predicted_ctr`` / ``avg_fraud_probability`` come from the ML models'
          own output (click_events.predicted_ctr, ml_prediction_logs).
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    WITH flagged AS (
                        SELECT DISTINCT user_id, timestamp
                        FROM fraud_events
                        WHERE fraud_score >= :fraud_threshold
                    ),
                    click_stats AS (
                        SELECT
                            ce.campaign_id,
                            SUM(CASE WHEN ce.clicked IS FALSE THEN 1 ELSE 0 END) AS impressions,
                            SUM(CASE WHEN ce.clicked IS TRUE THEN 1 ELSE 0 END)  AS raw_clicks,
                            SUM(CASE WHEN ce.clicked IS TRUE AND f.user_id IS NOT NULL
                                     THEN 1 ELSE 0 END)                          AS fraud_filtered,
                            SUM(CASE WHEN ce.clicked IS TRUE AND f.user_id IS NULL
                                          AND ce.actual_outcome = 1
                                     THEN 1 ELSE 0 END)                          AS conversions,
                            AVG(ce.predicted_ctr)                                AS avg_predicted_ctr
                        FROM click_events ce
                        LEFT JOIN flagged f
                               ON f.user_id = ce.user_id AND f.timestamp = ce.timestamp
                        WHERE ce.campaign_id IS NOT NULL
                        GROUP BY ce.campaign_id
                    ),
                    pred_stats AS (
                        SELECT campaign_id, AVG(fraud_probability) AS avg_fraud_prob
                        FROM ml_prediction_logs
                        GROUP BY campaign_id
                    )
                    SELECT
                        ac.campaign_id,
                        ac.campaign_name                   AS name,
                        ac.budget,
                        ac.spend,
                        ac.revenue,
                        ac.status,
                        COALESCE(cs.impressions, 0)        AS impressions,
                        COALESCE(cs.raw_clicks, 0)         AS raw_clicks,
                        COALESCE(cs.conversions, 0)        AS conversions,
                        COALESCE(cs.fraud_filtered, 0)     AS fraud_filtered,
                        COALESCE(cs.avg_predicted_ctr, 0)  AS avg_predicted_ctr,
                        COALESCE(ps.avg_fraud_prob, 0)     AS avg_fraud_prob
                    FROM ad_campaigns ac
                    LEFT JOIN click_stats cs ON cs.campaign_id = ac.campaign_id
                    LEFT JOIN pred_stats  ps ON ps.campaign_id = ac.campaign_id
                    ORDER BY ac.campaign_id
                    """
                ),
                {"fraud_threshold": FRAUD_SCORE_THRESHOLD},
            )
            rows = result.mappings().all()

            campaigns: List[CampaignCardResponse] = []
            for row in rows:
                impressions = int(row["impressions"] or 0)
                raw_clicks = int(row["raw_clicks"] or 0)
                fraud_filtered = min(int(row["fraud_filtered"] or 0), raw_clicks)
                clean_clicks = max(raw_clicks - fraud_filtered, 0)
                spend = float(row["spend"] or 0.0)
                revenue = float(row["revenue"] or 0.0)
                conversions = max(int(row["conversions"] or 0), 1)

                roas = round(revenue / spend, 2) if spend > 0 else 0.0
                cpa = round(spend / conversions, 2)

                fraud_pct = (fraud_filtered / raw_clicks * 100) if raw_clicks > 0 else 0.0
                if fraud_pct < FRAUD_RISK_MEDIUM_PCT:
                    fraud_risk = "LOW"
                elif fraud_pct < FRAUD_RISK_HIGH_PCT:
                    fraud_risk = "MEDIUM"
                else:
                    fraud_risk = "HIGH"

                actual_ctr = round(raw_clicks / impressions * 100, 2) if impressions > 0 else 0.0

                channel_key = str((int(row["campaign_id"]) % 4) + 1)
                bid_key = str((int(row["campaign_id"]) % 4) + 1)

                campaigns.append(
                    CampaignCardResponse(
                        campaign_id=int(row["campaign_id"]),
                        name=row["name"],
                        budget=float(row["budget"] or 0.0),
                        spend=spend,
                        revenue=revenue,
                        roas=roas,
                        cpa=cpa,
                        raw_clicks=raw_clicks,
                        clean_clicks=clean_clicks,
                        fraud_filtered=fraud_filtered,
                        fraud_risk=fraud_risk,
                        channel=CHANNEL_MAP.get(channel_key, "Programmatic"),
                        bid_strategy=BID_STRATEGY_MAP.get(bid_key, "Target ROAS"),
                        status=str(row["status"]).upper(),
                        impressions=impressions,
                        actual_ctr=actual_ctr,
                        predicted_ctr=round(float(row["avg_predicted_ctr"] or 0.0) * 100, 2),
                        avg_fraud_probability=round(float(row["avg_fraud_prob"] or 0.0) * 100, 2),
                    )
                )

            return CampaignIntelligenceResponse(campaigns=campaigns)

        except Exception as exc:
            logger.exception("CampaignsService.get_campaign_intelligence failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 3. Top Performing Ads
    # ------------------------------------------------------------------

    async def get_top_ads(self) -> List[TopAdResponse]:
        """
        Top ads ranked by *observed* CTR (clicks / impressions).

        - format / category come from ``ad_creatives``. Events store the ad as
          ``ad_NNN`` (zero padded creative id), so the join rebuilds that key.
        - Ads below MIN_IMPRESSIONS_FOR_RANKING sort after well-sampled ads so a
          1-impression / 1-click ad cannot claim a 100% CTR.
        - ``revenue`` is an estimate: the campaign's revenue split by this ad's
          share of the campaign's clean (non fraud-flagged) clicks. No per-ad
          revenue is stored.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    WITH flagged AS (
                        SELECT DISTINCT user_id, timestamp
                        FROM fraud_events
                        WHERE fraud_score >= :fraud_threshold
                    ),
                    ad_stats AS (
                        SELECT
                            ce.ad_id,
                            ce.campaign_id,
                            SUM(CASE WHEN ce.clicked IS FALSE THEN 1 ELSE 0 END) AS impressions,
                            SUM(CASE WHEN ce.clicked IS TRUE THEN 1 ELSE 0 END)  AS clicks,
                            SUM(CASE WHEN ce.clicked IS TRUE AND f.user_id IS NOT NULL
                                     THEN 1 ELSE 0 END)                          AS fraud_clicks,
                            AVG(ce.predicted_ctr)                                AS avg_predicted_ctr
                        FROM click_events ce
                        LEFT JOIN flagged f
                               ON f.user_id = ce.user_id AND f.timestamp = ce.timestamp
                        WHERE ce.ad_id IS NOT NULL AND ce.campaign_id IS NOT NULL
                        GROUP BY ce.ad_id, ce.campaign_id
                    ),
                    ranked AS (
                        SELECT
                            s.*,
                            SUM(s.clicks - s.fraud_clicks)
                                OVER (PARTITION BY s.campaign_id) AS campaign_clean_clicks
                        FROM ad_stats s
                    )
                    SELECT
                        r.ad_id,
                        r.campaign_id,
                        ac.campaign_name,
                        COALESCE(cr.format, 'Banner')     AS format,
                        COALESCE(cr.category, 'General')  AS category,
                        r.impressions,
                        r.clicks,
                        r.fraud_clicks,
                        COALESCE(r.avg_predicted_ctr, 0)  AS avg_predicted_ctr,
                        CASE WHEN r.impressions > 0
                             THEN r.clicks * 100.0 / r.impressions
                             ELSE 0 END                   AS ctr,
                        COALESCE(ac.revenue, 0)
                          * CASE WHEN r.campaign_clean_clicks > 0
                                 THEN (r.clicks - r.fraud_clicks)::float8
                                      / r.campaign_clean_clicks
                                 ELSE 0 END               AS revenue_est
                    FROM ranked r
                    JOIN ad_campaigns ac ON ac.campaign_id = r.campaign_id
                    LEFT JOIN ad_creatives cr
                        ON 'ad_' || CASE WHEN cr.ad_id < 1000
                                         THEN LPAD(cr.ad_id::text, 3, '0')
                                         ELSE cr.ad_id::text END = r.ad_id
                    ORDER BY (r.impressions >= :min_impressions) DESC, ctr DESC, r.ad_id
                    LIMIT :limit
                    """
                ),
                {
                    "limit": TOP_ADS_LIMIT,
                    "fraud_threshold": FRAUD_SCORE_THRESHOLD,
                    "min_impressions": MIN_IMPRESSIONS_FOR_RANKING,
                },
            )
            rows = result.mappings().all()

            return [
                TopAdResponse(
                    ad_id=str(row["ad_id"]),
                    campaign_id=int(row["campaign_id"]),
                    campaign_name=row["campaign_name"],
                    format=row["format"],
                    category=row["category"],
                    ctr=round(float(row["ctr"] or 0.0), 2),
                    revenue=round(float(row["revenue_est"] or 0.0), 2),
                    impressions=int(row["impressions"] or 0),
                    clicks=int(row["clicks"] or 0),
                    fraud_clicks=int(row["fraud_clicks"] or 0),
                    predicted_ctr=round(float(row["avg_predicted_ctr"] or 0.0) * 100, 2),
                )
                for row in rows
            ]

        except Exception as exc:
            logger.exception("CampaignsService.get_top_ads failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 4. Reports Center
    # ------------------------------------------------------------------

    async def get_reports(self) -> List[ReportResponse]:
        """Return the latest 6 available generated reports, newest first."""
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT report_id, title, report_type, pages, size_mb, file_path, created_at
                    FROM reports
                    ORDER BY created_at DESC
                    LIMIT 6
                    """
                )
            )
            rows = result.mappings().all()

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
            logger.exception("CampaignsService.get_reports failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 5. Scheduled Reports
    # ------------------------------------------------------------------

    @staticmethod
    def _roll_forward(next_run: datetime, frequency: str, now_utc: datetime) -> datetime:
        """
        The scheduler is simulated (nothing executes these reports), so a seeded ``next_run``
        in the past would show every schedule as "due now" forever. Roll it forward by whole
        periods to the next upcoming occurrence instead.
        """
        value = next_run if next_run.tzinfo is not None else next_run.replace(tzinfo=timezone.utc)
        if value > now_utc:
            return value
        step = timedelta(days={"daily": 1, "weekly": 7, "monthly": 30}.get(str(frequency).lower(), 1))
        periods = int((now_utc - value) / step) + 1
        return value + step * periods

    async def get_scheduled_reports(self) -> List[ScheduledReportResponse]:
        """Return the next 8 scheduled report definitions, ordered by next_run date."""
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

            now_utc = datetime.now(timezone.utc)
            items = [
                ScheduledReportResponse(
                    schedule_id=int(row["schedule_id"]),
                    name=row["name"],
                    frequency=row["frequency"],
                    next_run=self._roll_forward(row["next_run"], row["frequency"], now_utc),
                    enabled=bool(row["enabled"]),
                    created_at=row["created_at"],
                )
                for row in rows
            ]
            return sorted(items, key=lambda r: r.next_run)

        except Exception as exc:
            logger.exception("CampaignsService.get_scheduled_reports failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 6. Fraud Detection Feed
    # ------------------------------------------------------------------

    async def get_fraud_feed(self) -> FraudFeedResponse:
        """
        Return the 20 most recent fraud events, latest first.

        TODO (Redis): maintain a sorted set keyed by timestamp for O(1) lookups.
        TODO (Kafka): consume from fraud-events topic instead of polling DB.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT event_id, timestamp, ip_address, fraud_score,
                           fraud_category, status, severity
                    FROM fraud_events
                    ORDER BY timestamp DESC
                    LIMIT :limit
                    """
                ),
                {"limit": FRAUD_FEED_LIMIT},
            )
            rows = result.mappings().all()

            events = [
                FraudFeedItemResponse(
                    event_id=int(row["event_id"]),
                    timestamp=row["timestamp"],
                    ip_address=row["ip_address"],
                    fraud_score=float(row["fraud_score"]),
                    fraud_category=row["fraud_category"],
                    status=row["status"],
                    severity=row["severity"],
                )
                for row in rows
            ]
            period = "all_time"

            return FraudFeedResponse(
                period=period,
                events=events,
            )

        except Exception as exc:
            logger.exception("CampaignsService.get_fraud_feed failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 7. Fraud Summary
    # ------------------------------------------------------------------

    async def get_fraud_summary(self) -> FraudSummaryResponse:
        """
        Fraud analytics over the last FRAUD_SUMMARY_WINDOW_HOURS.

        - clean / suspicious / blocked are shares of *all scored events*
          (``ml_prediction_logs``), split on the pipeline's own thresholds:
          < 0.5 clean, 0.5-0.8 suspicious, >= 0.8 blocked. (``fraud_events`` only
          holds the flagged rows, so it cannot give a "clean" share.)
        - budget_saved = blocked *clicks* x ASSUMED_CPC_USD (an estimate: no
          per-click price is stored).
        - precision / recall cannot be computed from the database (there are no
          ground-truth fraud labels). They are read from the offline evaluation
          file when present; otherwise they are 0 with metrics_source="unavailable"
          so nothing is invented.
        """
        try:
            params = {
                "hours": FRAUD_SUMMARY_WINDOW_HOURS,
                "flag": FRAUD_SCORE_THRESHOLD,
                "block": FRAUD_BLOCK_THRESHOLD,
            }
            row = (
                await self.db.execute(
                    text(
                        """
                        SELECT
                            COUNT(*) AS total,
                            SUM(CASE WHEN fraud_probability >= :block THEN 1 ELSE 0 END) AS blocked,
                            SUM(CASE WHEN fraud_probability >= :flag
                                      AND fraud_probability <  :block THEN 1 ELSE 0 END) AS suspicious
                        FROM ml_prediction_logs
                        WHERE timestamp >= NOW() - make_interval(hours => :hours)
                        """
                    ),
                    params,
                )
            ).mappings().one()

            precision, recall, metrics_source = self._read_offline_fraud_metrics()

            total = int(row["total"] or 0)
            if total == 0:
                return FraudSummaryResponse(
                    blocked=0,
                    precision=precision,
                    recall=recall,
                    budget_saved=0.0,
                    clean_percent=0.0,
                    suspicious_percent=0.0,
                    blocked_percent=0.0,
                    metrics_source=metrics_source,
                    window_hours=FRAUD_SUMMARY_WINDOW_HOURS,
                    scored_events=0,
                )

            blocked = int(row["blocked"] or 0)
            suspicious = int(row["suspicious"] or 0)
            clean = max(total - blocked - suspicious, 0)

            blocked_clicks = int(
                (
                    await self.db.execute(
                        text(
                            """
                            SELECT COUNT(*) AS cnt
                            FROM fraud_events f
                            JOIN click_events ce
                              ON ce.user_id = f.user_id
                             AND ce.timestamp = f.timestamp
                             AND ce.clicked IS TRUE
                            WHERE f.fraud_score >= :block
                              AND f.timestamp >= NOW() - make_interval(hours => :hours)
                            """
                        ),
                        {"block": FRAUD_BLOCK_THRESHOLD, "hours": FRAUD_SUMMARY_WINDOW_HOURS},
                    )
                ).scalar_one()
                or 0
            )

            return FraudSummaryResponse(
                blocked=blocked,
                precision=precision,
                recall=recall,
                budget_saved=round(blocked_clicks * ASSUMED_CPC_USD, 2),
                clean_percent=round(clean / total * 100, 1),
                suspicious_percent=round(suspicious / total * 100, 1),
                blocked_percent=round(blocked / total * 100, 1),
                metrics_source=metrics_source,
                window_hours=FRAUD_SUMMARY_WINDOW_HOURS,
                scored_events=total,
            )

        except Exception as exc:
            logger.exception("CampaignsService.get_fraud_summary failed: %s", exc)
            raise

    @staticmethod
    def _read_offline_fraud_metrics() -> tuple[float, float, str]:
        """Precision / recall (%) from ml/reports/fraud_metrics.json, if it exists."""
        try:
            data = json.loads(OFFLINE_FRAUD_METRICS_PATH.read_text(encoding="utf-8"))
            p, r = float(data["precision"]), float(data["recall"])
            # accept 0-1 fractions or 0-100 percentages
            p, r = (p * 100, r * 100) if max(p, r) <= 1.0 else (p, r)
            return round(p, 1), round(r, 1), "offline_eval"
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0, 0.0, "unavailable"

    # ------------------------------------------------------------------
    # 8. Smart Placement Agent
    # ------------------------------------------------------------------

    async def get_placement_agent(self) -> List[PlacementLogResponse]:
        """
        Return the 3 most recent placement agent decision logs.
        
        Each log contains the action taken, expected reward, episode number,
        and creation timestamp.
        """
        try:
            result = await self.db.execute(
                text(
                    """
                    SELECT id, action, expected_reward, episode, created_at
                    FROM placement_agent_logs
                    ORDER BY created_at DESC
                    LIMIT :limit
                    """
                ),
                {"limit": PLACEMENT_LOG_LIMIT},
            )
            rows = result.mappings().all()

            logs: List[PlacementLogResponse] = [
                PlacementLogResponse(
                    action=row["action"],
                    expected_reward=float(row["expected_reward"]),
                    episode=int(row["episode"]),
                    created_at=row["created_at"],
                )
                for row in rows
            ]

            return logs

        except Exception as exc:
            logger.exception("CampaignsService.get_placement_agent failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 9. SHAP / ML Prediction Insights
    # ------------------------------------------------------------------

    async def get_shap_insights(self) -> List[SHAPCampaignResponse]:
        """
        Per-campaign SHAP feature contributions.

        Primary source: live rows the synthetic runner writes with the CTR
        model's real SHAP output (``prediction_id IS NOT NULL``) over the last
        SHAP_LIVE_LOOKBACK_HOURS. Features are ranked by |mean SHAP|.
        Fallback: the seeded rows (``prediction_id IS NULL``) when no live rows
        exist, flagged with ``source="seed"``.
        """
        try:
            live_rows = (
                await self.db.execute(
                    text(
                        """
                        WITH top_campaigns AS (
                            SELECT campaign_id, AVG(click_probability) AS avg_ctr
                            FROM ml_prediction_logs
                            WHERE timestamp >= NOW() - make_interval(hours => :hours)
                              AND campaign_id IN (
                                  SELECT DISTINCT campaign_id FROM shap_insights
                                  WHERE prediction_id IS NOT NULL
                                    AND created_at >= NOW() - make_interval(hours => :hours)
                              )
                            GROUP BY campaign_id
                            ORDER BY avg_ctr DESC
                            LIMIT :campaign_limit
                        )
                        SELECT
                            si.campaign_id,
                            ac.campaign_name,
                            tc.avg_ctr          AS avg_predicted_ctr,
                            si.feature_name,
                            AVG(si.shap_value)  AS avg_shap_value
                        FROM shap_insights si
                        JOIN top_campaigns tc ON tc.campaign_id = si.campaign_id
                        JOIN ad_campaigns ac  ON ac.campaign_id = si.campaign_id
                        WHERE si.prediction_id IS NOT NULL
                          AND si.created_at >= NOW() - make_interval(hours => :hours)
                        GROUP BY si.campaign_id, ac.campaign_name, tc.avg_ctr, si.feature_name
                        """
                    ),
                    {
                        "hours": SHAP_LIVE_LOOKBACK_HOURS,
                        "campaign_limit": SHAP_CAMPAIGN_LIMIT,
                    },
                )
            ).mappings().all()

            if live_rows:
                live_map: Dict[int, Dict[str, Any]] = {}
                for row in live_rows:
                    cid = int(row["campaign_id"])
                    entry = live_map.setdefault(
                        cid,
                        {
                            "campaign_name": row["campaign_name"],
                            "predicted_ctr": round(float(row["avg_predicted_ctr"] or 0.0) * 100, 2),
                            "features": [],
                        },
                    )
                    entry["features"].append(
                        SHAPFeatureResponse(
                            feature=row["feature_name"],
                            shap_value=round(float(row["avg_shap_value"]), 4),
                        )
                    )

                ordered = sorted(
                    live_map.items(), key=lambda kv: kv[1]["predicted_ctr"], reverse=True
                )
                return [
                    SHAPCampaignResponse(
                        campaign_id=cid,
                        campaign_name=v["campaign_name"],
                        predicted_ctr=v["predicted_ctr"],
                        auc_score=None,
                        features=sorted(
                            v["features"], key=lambda f: abs(f.shap_value), reverse=True
                        )[:SHAP_FEATURES_PER_CAMPAIGN],
                        source="live",
                    )
                    for cid, v in ordered
                ]

            # ---- fallback: seeded demo rows (original behaviour) ----
            result = await self.db.execute(
                text(
                    """
                    SELECT
                        si.campaign_id,
                        ac.campaign_name,
                        AVG(si.predicted_ctr)  AS avg_predicted_ctr,
                        AVG(si.auc_score)      AS avg_auc_score,
                        si.feature_name,
                        AVG(si.shap_value)     AS avg_shap_value
                    FROM shap_insights si
                    JOIN ad_campaigns ac ON ac.campaign_id = si.campaign_id
                    WHERE si.prediction_id IS NULL
                      AND si.campaign_id IN (
                        SELECT campaign_id
                        FROM shap_insights
                        WHERE prediction_id IS NULL
                        GROUP BY campaign_id
                        ORDER BY AVG(predicted_ctr) DESC, AVG(auc_score) DESC
                        LIMIT 6
                    )
                    GROUP BY si.campaign_id, ac.campaign_name, si.feature_name
                    ORDER BY avg_predicted_ctr DESC, avg_shap_value DESC
                    """
                )
            )
            rows = result.mappings().all()

            campaign_map: Dict[int, Dict[str, Any]] = {}
            for row in rows:
                cid = int(row["campaign_id"])
                if cid not in campaign_map:
                    campaign_map[cid] = {
                        "campaign_id": cid,
                        "campaign_name": row["campaign_name"],
                        "predicted_ctr": round(float(row["avg_predicted_ctr"]) * 100, 2),
                        "auc_score": round(float(row["avg_auc_score"]), 3)
                        if row["avg_auc_score"] is not None
                        else None,
                        "features": [],
                    }
                campaign_map[cid]["features"].append(
                    SHAPFeatureResponse(
                        feature=row["feature_name"],
                        shap_value=round(float(row["avg_shap_value"]), 4),
                    )
                )

            return [
                SHAPCampaignResponse(
                    campaign_id=v["campaign_id"],
                    campaign_name=v["campaign_name"],
                    predicted_ctr=v["predicted_ctr"],
                    auc_score=v["auc_score"],
                    features=v["features"],
                    source="seed",
                )
                for v in campaign_map.values()
            ]

        except Exception as exc:
            logger.exception("CampaignsService.get_shap_insights failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # 10. Campaign Model Insights (CTR / fraud / recommendation health)
    # ------------------------------------------------------------------

    async def get_campaign_model_insights(self) -> CampaignModelInsightsResponse:
        """
        Live ML intelligence for the Campaigns page, mirroring the Dashboard's
        model-intelligence block but also broken down per campaign.

        Everything comes from ``ml_prediction_logs`` (one row per scored event)
        over the last MODEL_INSIGHT_WINDOW_MINUTES.
        """
        try:
            now_utc = datetime.now(timezone.utc)
            params = {
                "minutes": MODEL_INSIGHT_WINDOW_MINUTES,
                "high": FRAUD_SCORE_THRESHOLD,
                "critical": FRAUD_CRITICAL_THRESHOLD,
            }

            overall_row = (
                await self.db.execute(
                    text(
                        """
                        SELECT
                            COUNT(*)                                   AS n,
                            AVG(click_probability)                     AS ctr_avg,
                            MIN(click_probability)                     AS ctr_min,
                            MAX(click_probability)                     AS ctr_max,
                            AVG(fraud_probability)                     AS fraud_avg,
                            MIN(fraud_probability)                     AS fraud_min,
                            MAX(fraud_probability)                     AS fraud_max,
                            SUM(CASE WHEN fraud_probability >= :high     THEN 1 ELSE 0 END) AS high_risk,
                            SUM(CASE WHEN fraud_probability >= :critical THEN 1 ELSE 0 END) AS critical,
                            AVG(recommendation_score)                  AS rec_avg,
                            COUNT(DISTINCT ad_id)                      AS unique_ads,
                            AVG(inference_latency_ms)                  AS lat_avg,
                            percentile_cont(0.95)
                                WITHIN GROUP (ORDER BY inference_latency_ms) AS lat_p95
                        FROM ml_prediction_logs
                        WHERE timestamp >= NOW() - make_interval(mins => :minutes)
                        """
                    ),
                    params,
                )
            ).mappings().one()

            per_campaign = (
                await self.db.execute(
                    text(
                        """
                        SELECT
                            m.campaign_id,
                            ac.campaign_name,
                            COUNT(*)                                   AS n,
                            AVG(m.click_probability)                   AS ctr_avg,
                            AVG(m.fraud_probability)                   AS fraud_avg,
                            SUM(CASE WHEN m.fraud_probability >= :high THEN 1 ELSE 0 END) AS high_risk,
                            AVG(m.recommendation_score)                AS rec_avg,
                            AVG(m.inference_latency_ms)                AS lat_avg
                        FROM ml_prediction_logs m
                        JOIN ad_campaigns ac ON ac.campaign_id = m.campaign_id
                        WHERE m.timestamp >= NOW() - make_interval(mins => :minutes)
                        GROUP BY m.campaign_id, ac.campaign_name
                        ORDER BY n DESC, m.campaign_id
                        """
                    ),
                    {k: params[k] for k in ("minutes", "high")},
                )
            ).mappings().all()

            def _f(value: Any, digits: int = 4) -> Optional[float]:
                return round(float(value), digits) if value is not None else None

            n = int(overall_row["n"] or 0)
            status_value = "healthy" if n > 0 else "no_data"

            return CampaignModelInsightsResponse(
                timestamp=now_utc,
                window_minutes=MODEL_INSIGHT_WINDOW_MINUTES,
                ctr_model=CTRModelInsight(
                    status=status_value,
                    prediction_count=n,
                    average_prediction=_f(overall_row["ctr_avg"]),
                    min_prediction=_f(overall_row["ctr_min"]),
                    max_prediction=_f(overall_row["ctr_max"]),
                ),
                fraud_model=FraudModelInsight(
                    status=status_value,
                    prediction_count=n,
                    average_risk=_f(overall_row["fraud_avg"]),
                    min_risk=_f(overall_row["fraud_min"]),
                    max_risk=_f(overall_row["fraud_max"]),
                    high_risk_count=int(overall_row["high_risk"] or 0),
                    critical_count=int(overall_row["critical"] or 0),
                ),
                recommendation_engine=RecommendationInsight(
                    status=status_value,
                    recommendation_count=n,
                    unique_ads=int(overall_row["unique_ads"] or 0),
                    average_score=_f(overall_row["rec_avg"]),
                ),
                latency=LatencyInsight(
                    average_ms=_f(overall_row["lat_avg"], 2),
                    p95_ms=_f(overall_row["lat_p95"], 2),
                ),
                campaigns=[
                    CampaignModelInsightItem(
                        campaign_id=int(r["campaign_id"]),
                        campaign_name=r["campaign_name"],
                        prediction_count=int(r["n"] or 0),
                        avg_click_probability=_f(r["ctr_avg"]),
                        avg_fraud_probability=_f(r["fraud_avg"]),
                        high_risk_count=int(r["high_risk"] or 0),
                        avg_recommendation_score=_f(r["rec_avg"]),
                        avg_latency_ms=_f(r["lat_avg"], 2),
                    )
                    for r in per_campaign
                ],
            )

        except Exception as exc:
            logger.exception("CampaignsService.get_campaign_model_insights failed: %s", exc)
            raise

    # ------------------------------------------------------------------
    # WebSocket helpers
    # ------------------------------------------------------------------

    async def get_live_update(self) -> CampaignLiveUpdate:
        """Snapshot for the /ws/campaigns/live push: KPIs plus live ML signals."""
        overview = await self.get_live_overview()
        point = await self.get_chart_update()

        stats = (
            await self.db.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS n,
                        SUM(CASE WHEN fraud_probability >= :flag THEN 1 ELSE 0 END) AS high_risk,
                        percentile_cont(0.95)
                            WITHIN GROUP (ORDER BY inference_latency_ms) AS lat_p95
                    FROM ml_prediction_logs
                    WHERE timestamp >= NOW() - make_interval(mins => :minutes)
                    """
                ),
                {"flag": FRAUD_SCORE_THRESHOLD, "minutes": MODEL_INSIGHT_WINDOW_MINUTES},
            )
        ).mappings().one()

        return CampaignLiveUpdate(
            events_per_second=overview.events_per_second,
            active_users=overview.active_users,
            fraud_blocked_today=overview.fraud_blocked_today,
            avg_latency_ms=overview.avg_latency_ms,
            timestamp=datetime.now(timezone.utc).isoformat(),
            ctr=point.ctr,
            predicted_ctr=point.predicted_ctr,
            fraud_rate=point.fraud_rate,
            prediction_count_15m=int(stats["n"] or 0),
            high_risk_count_15m=int(stats["high_risk"] or 0),
            p95_latency_ms=round(float(stats["lat_p95"]), 2) if stats["lat_p95"] is not None else None,
        )

    async def get_chart_update(self) -> CampaignChartUpdate:
        """Latest one-minute chart point for /ws/campaigns/chart (observed + predicted CTR)."""
        row = (
            await self.db.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS events,
                        SUM(CASE WHEN clicked IS TRUE  THEN 1 ELSE 0 END) AS clicks,
                        SUM(CASE WHEN clicked IS FALSE THEN 1 ELSE 0 END) AS impressions,
                        AVG(predicted_ctr) AS avg_ctr
                    FROM click_events
                    WHERE timestamp >= NOW() - INTERVAL '1 minute'
                    """
                )
            )
        ).mappings().one()

        events = int(row["events"] or 0)
        clicks = int(row["clicks"] or 0)
        impressions = int(row["impressions"] or 0)

        fraud_cnt = int(
            (
                await self.db.execute(
                    text(
                        "SELECT COUNT(*) FROM fraud_events "
                        "WHERE timestamp >= NOW() - INTERVAL '1 minute'"
                    )
                )
            ).scalar_one()
            or 0
        )

        return CampaignChartUpdate(
            time=datetime.now(timezone.utc).strftime("%H:%M:%S"),
            # a minute with no events is "no data", not 0% — returning 0 draws a false dip
            ctr=round(clicks / impressions * 100, 2) if impressions > 0 else None,
            fraud_rate=round(fraud_cnt / events * 100, 2) if events > 0 else None,
            events=events,
            predicted_ctr=round(float(row["avg_ctr"]) * 100, 2) if events > 0 and row["avg_ctr"] is not None else None,
        )

    async def get_latest_fraud_event(self) -> Optional[FraudFeedUpdate]:
        """Most recent single fraud event for the fraud-feed WebSocket."""
        result = await self.db.execute(
            text(
                """
                SELECT event_id, timestamp, ip_address, fraud_score,
                       fraud_category, status, severity
                FROM fraud_events
                ORDER BY timestamp DESC
                LIMIT 1
                """
            )
        )
        row = result.mappings().one_or_none()
        if not row:
            return None

        return FraudFeedUpdate(
            event_id=int(row["event_id"]),
            timestamp=row["timestamp"],
            ip_address=row["ip_address"],
            fraud_score=float(row["fraud_score"]),
            fraud_category=row["fraud_category"],
            status=row["status"],
            severity=row["severity"],
        )