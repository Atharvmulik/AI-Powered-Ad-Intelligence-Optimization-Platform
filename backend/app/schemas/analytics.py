"""
Pydantic v2 schemas for the Analytics module.

All response models are typed, validated, and serialization-ready.
Designed for direct use as FastAPI response_model targets by
analytics.py, analytics_service.py, and analytics_ws.py.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, ConfigDict


# ---------------------------------------------------------------------------
# Shared / Primitives
# ---------------------------------------------------------------------------


class CTRDataPoint(BaseModel):
    """A single time-bucketed CTR snapshot for the live trend chart."""

    model_config = ConfigDict(from_attributes=True)

    timestamp: str = Field(..., description="HH:MM:SS bucket label for the chart x-axis")
    ctr: float = Field(..., description="Click-through rate for this time bucket (%)")
    predicted_ctr: Optional[float] = Field(
        default=None,
        description="Mean model-predicted CTR for this bucket (%)",
    )
    raw_ctr: Optional[float] = Field(
        default=None,
        description="Actual CTR for this bucket before fraud filtering (%); ctr is the fraud-filtered value",
    )
    events: int = Field(..., description="Total click events recorded in this bucket")


class PieChartItem(BaseModel):
    """A single segment of a pie or donut distribution chart."""

    model_config = ConfigDict(from_attributes=True)

    label: str = Field(..., description="Channel or segment label (e.g. 'Search Ads')")
    percentage: float = Field(..., description="Percentage share of total clicks (0–100)")
    clicks: int = Field(..., description="Absolute click count for this segment")


class InterestItem(BaseModel):
    """A single user interest category with its relative weight."""

    model_config = ConfigDict(from_attributes=True)

    category: str = Field(..., description="Interest category label (e.g. 'Technology')")
    percentage: float = Field(..., description="Percentage of users attributed to this category")


class FraudEventItem(BaseModel):
    """A single fraud event entry returned inside FraudMonitorResponse."""

    model_config = ConfigDict(from_attributes=True)

    timestamp: datetime = Field(..., description="UTC timestamp of the fraud event")
    ip_address: str = Field(..., description="Source IP address of the suspicious request")
    fraud_score: float = Field(..., ge=0.0, le=1.0, description="Model-assigned fraud probability (0.0–1.0)")
    category: str = Field(..., description="Fraud category (e.g. 'Bot Traffic', 'Click Injection')")
    action: str = Field(..., description="Action taken by the system (e.g. 'Blocked', 'Flagged')")
    severity: str = Field(..., description="Severity level: Low | Medium | High | Critical")


class CampaignPerformanceItem(BaseModel):
    """Per-campaign performance row inside CampaignPerformanceResponse."""

    model_config = ConfigDict(from_attributes=True)

    campaign_name: str = Field(..., description="Display name of the campaign")
    advertiser: str = Field(..., description="Advertiser or brand running the campaign")
    raw_clicks: int = Field(..., description="Total raw click events before fraud filtering")
    fraud_filtered: int = Field(..., description="Click events removed by the fraud detection model")
    effective_ctr: float = Field(..., description="CTR computed on clean (post-filter) clicks (%)")
    spend: float = Field(..., description="Total ad spend for this campaign ($)")
    roas: float = Field(..., description="Return on Ad Spend = revenue / spend")
    status: str = Field(..., description="Current delivery status: ACTIVE | PAUSED | COMPLETED")


class PlacementPerformanceItem(BaseModel):
    """Per-placement performance row inside PlacementPerformanceResponse."""

    model_config = ConfigDict(from_attributes=True)

    placement: str = Field(..., description="Placement slot identifier (e.g. 'Above the Fold')")
    impressions: int = Field(..., description="Total impressions served through this placement")
    ctr: float = Field(..., description="Click-through rate for this placement (%)")
    revenue: float = Field(..., description="Revenue generated through this placement ($)")
    performance_percentage: float = Field(
        ..., description="Performance score relative to the best placement (0–100)"
    )
    is_best: bool = Field(..., description="True if this is the highest-performing placement")


class TopAdAnalyticsResponse(BaseModel):
    """A single top-performing ad entry ranked by CTR."""

    model_config = ConfigDict(from_attributes=True)

    rank: int = Field(..., description="Rank position (1 = highest CTR)")
    campaign: str = Field(..., description="Campaign name the ad belongs to")
    brand: str = Field(..., description="Brand or advertiser name")
    category: str = Field(..., description="Ad creative category (e.g. 'E-commerce', 'SaaS')")
    status: str = Field(..., description="Current ad delivery status: ACTIVE | PAUSED | COMPLETED")
    ctr: float = Field(..., description="Click-through rate for this ad (%)")
    revenue: float = Field(..., description="Revenue attributed to this ad ($)")


class TerminalLogItem(BaseModel):
    """A single AI system terminal log entry."""

    model_config = ConfigDict(from_attributes=True)

    timestamp: datetime = Field(..., description="UTC timestamp when the log entry was recorded")
    message: str = Field(..., description="Human-readable log message from the AI pipeline")
    type: str = Field(..., description="Log source type (e.g. 'ML', 'Placement', 'Fraud')")
    status: str = Field(..., description="Processing status: SUCCESS | WARNING | ERROR | INFO")


# ---------------------------------------------------------------------------
# 1. Analytics Overview
# ---------------------------------------------------------------------------


class AnalyticsOverviewResponse(BaseModel):
    """Aggregated analytics dashboard KPIs with period-over-period comparison values."""

    model_config = ConfigDict(from_attributes=True)

    active_users: int = Field(..., description="Users active in the current measurement window")
    previous_active_users: int = Field(..., description="Active users in the previous equivalent window")
    events_per_second: float = Field(..., description="Current platform event throughput (events/sec)")
    previous_events_per_second: float = Field(..., description="Events per second in the prior period")
    avg_bid_latency: float = Field(..., description="Average ML bid inference latency in milliseconds")
    previous_avg_bid_latency: float = Field(..., description="Average bid latency in the prior period (ms)")
    fraud_rate: float = Field(..., description="Current fraud rate as a percentage of total events")
    previous_fraud_rate: float = Field(..., description="Fraud rate in the prior period (%)")
    current_ctr: float = Field(..., description="Current overall click-through rate (%)")
    raw_ctr: Optional[float] = Field(default=None, description="Actual CTR before fraud filtering (%)")
    predicted_ctr: Optional[float] = Field(default=None, description="Mean model-predicted CTR (%)")
    summary: str = Field(..., description="Natural-language summary of the current analytics state")


# ---------------------------------------------------------------------------
# 2 & 3. CTR Trend
# ---------------------------------------------------------------------------


class CTRTrendResponse(BaseModel):
    """Rolling CTR trend data for the live analytics chart."""

    model_config = ConfigDict(from_attributes=True)

    current_ctr: float = Field(..., description="Fraud-filtered CTR (%) across the points below: clean clicks / impressions")
    current_raw_ctr: Optional[float] = Field(None, description="Same window before removing fraud-flagged clicks (%)")
    current_predicted_ctr: Optional[float] = Field(None, description="Event-weighted mean CTR predicted by the model (%)")
    target_ctr: float = Field(..., description="Configured target CTR threshold for chart reference (%)")
    points: List[CTRDataPoint] = Field(
        default_factory=list,
        description="Last 20 time-bucketed CTR data points ordered oldest to newest",
    )


# ---------------------------------------------------------------------------
# 4 & 5. Click Distribution
# ---------------------------------------------------------------------------


class ClickDistributionResponse(BaseModel):
    """Click distribution breakdown across advertising channels."""

    model_config = ConfigDict(from_attributes=True)

    total_clicks: int = Field(..., description="Aggregate click count across all channels")
    channels: List[PieChartItem] = Field(
        default_factory=list,
        description="Per-channel click counts and percentage shares",
    )


# ---------------------------------------------------------------------------
# 6. Engagement Analytics
# ---------------------------------------------------------------------------


class EngagementResponse(BaseModel):
    """User engagement metrics for the current measurement window."""

    model_config = ConfigDict(from_attributes=True)

    average_session_duration: float = Field(
        ..., description="Mean session duration across active users (seconds)"
    )
    bounce_rate: float = Field(
        ..., description="Percentage of sessions that ended after a single page view"
    )
    returning_users: int = Field(
        ..., description="Count of users who have returned within the current window"
    )
    engagement_score: float = Field(
        ..., description="Composite engagement score derived from duration, bounce, and return signals (0–100)"
    )


# ---------------------------------------------------------------------------
# 7. Device Split
# ---------------------------------------------------------------------------


class DeviceSplitResponse(BaseModel):
    """Percentage distribution of active users across device categories."""

    model_config = ConfigDict(from_attributes=True)

    desktop: float = Field(..., description="Percentage of traffic originating from Desktop devices")
    mobile: float = Field(..., description="Percentage of traffic originating from Mobile devices")
    tablet: float = Field(..., description="Percentage of traffic originating from Tablet devices")
    total_users: int = Field(..., description="Total user count used as the denominator for percentages")


# ---------------------------------------------------------------------------
# 8. Top Performing Ads — uses TopAdAnalyticsResponse (defined in shared)
# ---------------------------------------------------------------------------

# TopAdAnalyticsResponse defined above in shared section.


# ---------------------------------------------------------------------------
# 9. AI Growth Prediction
# ---------------------------------------------------------------------------


class GrowthForecastPoint(BaseModel):
    """A single forward-looking data point in the growth forecast series."""

    model_config = ConfigDict(from_attributes=True)

    period: str = Field(..., description="Forecast period label (e.g. 'Week 1', 'Month 2')")
    predicted_value: float = Field(..., description="Predicted metric value for this period")

class DailyCtrPoint(BaseModel):
    day: str = Field(..., description="YYYY-MM-DD")
    ctr: float = Field(..., description="Clean clicks / impressions that day (%)")
    impressions: int = Field(..., description="Impressions that day")
    
class AIGrowthPredictionResponse(BaseModel):
    """ML model forward-looking growth prediction."""

    model_config = ConfigDict(from_attributes=True)

    prediction_accuracy: float = Field(
        ...,
        description="Calibration accuracy (%) = 100 x (1 - expected calibration error) over the last 24 h",
    )

    recommendation_score: float = Field(
        ...,
        description="Recommendation score (0-1 or normalized score).",
    )

    fraud_probability: float = Field(
        ...,
        description="Average fraud probability.",
    )

    click_probability: float = Field(
        ...,
        description="Average click probability.",
    )

    growth_forecast: float = Field(
        ...,
        description="Projected next-day change (%) in fraud-filtered CTR versus the 7-day mean (linear trend)",
    )

    confidence: float = Field(
        ...,
        description="R-squared (%) of the linear CTR trend fit behind growth_forecast; 0 when there is too little data",
    )

    forecast_confidence: Literal["Low", "Medium", "High"] = Field("Low", description="High: 5+ days and R² >= 0.6. Medium: 4+ days and R² >= 0.3. Otherwise Low.")
    projected_ctr: Optional[float] = Field(None, description="Trend-line CTR (%) for tomorrow; null with fewer than 3 usable days")
    daily_ctr: List[DailyCtrPoint] = Field(default_factory=list, description="Last 7 days of fraud-filtered CTR behind the forecast")
    
    model_version: str = Field(
        ...,
        description="Latest deployed ML model version.",
    )

# ---------------------------------------------------------------------------
# 10 & 11. User Interests
# ---------------------------------------------------------------------------


class UserInterestResponse(BaseModel):
    """Distribution of user interest categories inferred from engagement signals."""

    model_config = ConfigDict(from_attributes=True)

    interests: List[InterestItem] = Field(
        default_factory=list,
        description="List of interest categories with percentage share of total user signal",
    )


# ---------------------------------------------------------------------------
# 12. Conversion Funnel
# ---------------------------------------------------------------------------


class ConversionFunnelResponse(BaseModel):
    """Full advertising conversion funnel with stage counts and drop-off rates."""

    model_config = ConfigDict(from_attributes=True)

    impressions: int = Field(..., description="Total ad impressions served (top of funnel)")
    clicks: int = Field(..., description="Total click events recorded")
    conversions: int = Field(..., description="Total conversion events (e.g. sign-ups, purchases)")
    revenue_events: int = Field(..., description="Total revenue-generating events (bottom of funnel)")
    click_rate: float = Field(..., description="Clicks as a percentage of impressions (%)")
    conversion_rate: float = Field(..., description="Conversions as a percentage of clicks (%)")
    revenue_rate: float = Field(..., description="Revenue events as a percentage of conversions (%)")
    impression_drop: float = Field(
        ..., description="Drop-off percentage from impressions to clicks (%)"
    )
    click_drop: float = Field(
        ..., description="Drop-off percentage from clicks to conversions (%)"
    )
    conversion_drop: float = Field(
        ..., description="Drop-off percentage from conversions to revenue events (%)"
    )


# ---------------------------------------------------------------------------
# 13 & 14. Placement Performance
# ---------------------------------------------------------------------------


class PlacementPerformanceResponse(BaseModel):
    """Aggregated placement performance across all active ad slots."""

    model_config = ConfigDict(from_attributes=True)

    placements: List[PlacementPerformanceItem] = Field(
        default_factory=list,
        description="Per-placement performance records ordered by revenue descending",
    )


# ---------------------------------------------------------------------------
# 15 & 16. Fraud Monitor
# ---------------------------------------------------------------------------


class FraudMonitorResponse(BaseModel):
    """Real-time fraud monitoring snapshot with event feed and aggregate counters."""

    model_config = ConfigDict(from_attributes=True)

    blocked_today: int = Field(..., description="Total fraud events blocked since midnight UTC")
    flagged: int = Field(..., description="Events currently in a Flagged / under-review state")
    clean: int = Field(..., description="Events cleared as legitimate traffic")
    events: List[FraudEventItem] = Field(
        default_factory=list,
        description="Latest fraud events ordered by timestamp descending",
    )


# ---------------------------------------------------------------------------
# 17 & 18. Campaign Performance
# ---------------------------------------------------------------------------


class CampaignPerformanceResponse(BaseModel):
    """Aggregated performance summary across all campaigns."""

    model_config = ConfigDict(from_attributes=True)

    campaigns: List[CampaignPerformanceItem] = Field(
        default_factory=list,
        description="Per-campaign performance records ordered by spend descending",
    )


# ---------------------------------------------------------------------------
# 19 & 20. Analytics Terminal
# ---------------------------------------------------------------------------


class AnalyticsTerminalResponse(BaseModel):
    """Latest AI system log entries powering the analytics terminal view."""

    model_config = ConfigDict(from_attributes=True)

    logs: List[TerminalLogItem] = Field(
        default_factory=list,
        description="AI pipeline log entries ordered by timestamp descending",
    )


# ---------------------------------------------------------------------------
# 21. Report Response
# ---------------------------------------------------------------------------


class ReportResponse(BaseModel):
    """A generated analytics report record."""

    model_config = ConfigDict(from_attributes=True)

    report_id: int = Field(..., description="Primary key of the report record")
    title: str = Field(..., description="Human-readable report title")
    report_type: str = Field(..., description="Report category (e.g. 'Campaign', 'Fraud', 'Revenue')")
    pages: int = Field(..., description="Number of pages in the generated report")
    size_mb: float = Field(..., description="File size in megabytes")
    file_path: str = Field(..., description="Relative path to the generated report file")
    created_at: datetime = Field(..., description="UTC timestamp when the report was generated")


# ---------------------------------------------------------------------------
# 22. Scheduled Report Response
# ---------------------------------------------------------------------------


class ScheduledReportResponse(BaseModel):
    """A scheduled report definition controlling automated report generation."""

    model_config = ConfigDict(from_attributes=True)

    schedule_id: int = Field(..., description="Primary key of the scheduled report definition")
    name: str = Field(..., description="Display name of the scheduled report")
    frequency: str = Field(..., description="Delivery frequency: Daily | Weekly | Monthly")
    next_run: datetime = Field(..., description="UTC timestamp of the next scheduled generation")
    enabled: bool = Field(..., description="Whether this schedule is currently active")
    created_at: datetime = Field(..., description="UTC timestamp when the schedule was created")


# ---------------------------------------------------------------------------
# WebSocket Lightweight Models
# ---------------------------------------------------------------------------


class AnalyticsLiveUpdate(BaseModel):
    """
    Lightweight analytics snapshot pushed via WebSocket on each tick.

    Contains only the fields required for the live KPI banner to avoid
    over-fetching on high-frequency push intervals.
    """

    model_config = ConfigDict(from_attributes=True)

    active_users: int = Field(..., description="Users active at the moment of this update")
    events_per_second: float = Field(..., description="Platform event throughput at the moment of this update")
    avg_bid_latency: float = Field(..., description="Average ML bid latency at the moment of this update (ms)")
    fraud_rate: float = Field(..., description="Current fraud rate at the moment of this update (%)")
    current_ctr: float = Field(..., description="Current overall CTR at the moment of this update (%)")
    raw_ctr: Optional[float] = Field(default=None, description="Actual CTR before fraud filtering (%)")
    predicted_ctr: Optional[float] = Field(default=None, description="Mean model-predicted CTR (%)")
    timestamp: str = Field(..., description="ISO 8601 UTC timestamp of this push event")


class CTRUpdate(BaseModel):
    """
    Single CTR data point pushed via WebSocket for the live CTR trend chart.

    Appended client-side to the existing chart series on each tick.
    """

    model_config = ConfigDict(from_attributes=True)

    timestamp: str = Field(..., description="HH:MM:SS label for the new chart data point")
    ctr: float = Field(..., description="CTR value for this tick (%)")
    predicted_ctr: Optional[float] = Field(
        default=None,
        description="Mean model-predicted CTR for this tick (%)",
    )
    raw_ctr: Optional[float] = Field(
        default=None,
        description="Actual CTR for this tick before fraud filtering (%); ctr is the fraud-filtered value",
    )
    events: int = Field(..., description="Total events recorded in the current tick window")


class FraudMonitorUpdate(BaseModel):
    """
    Single fraud event pushed via WebSocket to update the live fraud monitor feed.

    Contains the minimum fields needed to render a new row in the event table.
    """

    model_config = ConfigDict(from_attributes=True)

    timestamp: datetime = Field(..., description="UTC timestamp of the fraud event")
    ip_address: str = Field(..., description="Source IP address of the suspicious request")
    fraud_score: float = Field(..., ge=0.0, le=1.0, description="Model-assigned fraud probability (0.0–1.0)")
    category: str = Field(..., description="Fraud category (e.g. 'Bot Traffic', 'Click Injection')")
    action: str = Field(..., description="Action taken by the system (e.g. 'Blocked', 'Flagged')")


class TerminalLogUpdate(BaseModel):
    """
    Single terminal log entry pushed via WebSocket to the analytics terminal view.

    Appended client-side to the scrolling log display on each push.
    """

    model_config = ConfigDict(from_attributes=True)

    timestamp: datetime = Field(..., description="UTC timestamp when the log entry was recorded")
    message: str = Field(..., description="Human-readable log message from the AI pipeline")
    type: str = Field(..., description="Log source type (e.g. 'ML', 'Placement', 'Fraud')")
    status: str = Field(..., description="Processing status: SUCCESS | WARNING | ERROR | INFO")


# ---------------------------------------------------------------------------
# Phase D: ML panels
# ---------------------------------------------------------------------------

from app.schemas.dashboard import (  # noqa: E402  (grouped with the ML schemas on purpose)
    AIAdDecisionResponse,
    CampaignOpportunityRadarResponse,
    ModelIntelligenceResponse,
)


class CalibrationBucket(BaseModel):
    """Predicted vs actual click rate for one slice of predicted probability."""

    bin_start: float = Field(..., description="Lower edge of the predicted-probability bin (0-1)")
    bin_end: float = Field(..., description="Upper edge of the predicted-probability bin (0-1)")
    mean_predicted: float = Field(..., description="Mean predicted click probability in this bin")
    actual_rate: float = Field(..., description="Observed click rate in this bin (0-1)")
    count: int = Field(..., description="Events in this bin")


class LatencyStats(BaseModel):
    """Inference latency distribution from ml_prediction_logs."""

    sample_size: int = Field(..., description="Predictions measured")
    mean_ms: Optional[float] = None
    p50_ms: Optional[float] = None
    p95_ms: Optional[float] = None
    target_ms: float = Field(..., description="ML inference latency budget (ms)")
    over_target_share: Optional[float] = Field(None, description="Share of predictions slower than the target (0-1)")


class ModelPerformanceResponse(BaseModel):
    """How well the CTR model's predictions match what users actually did."""

    window_hours: int
    sample_size: int
    mean_predicted: Optional[float] = Field(None, description="Mean predicted click probability (0-1)")
    actual_rate: Optional[float] = Field(None, description="Observed click rate (0-1)")
    brier_score: Optional[float] = Field(None, description="Mean squared error of the probabilities (lower is better)")
    brier_baseline: Optional[float] = Field(None, description="Brier score of always predicting the base rate")
    brier_skill: Optional[float] = Field(None, description="1 - brier/baseline; above 0 beats the base rate")
    auc: Optional[float] = Field(None, description="ROC AUC on the most recent events (0.5 = no discrimination)")
    ece: Optional[float] = Field(None, description="Expected calibration error (0-1)")
    calibration_accuracy: Optional[float] = Field(None, description="100 x (1 - ece)")
    buckets: List[CalibrationBucket] = Field(default_factory=list)
    latency: LatencyStats


class FraudScoreBucket(BaseModel):
    bin_start: float
    bin_end: float
    count: int


class FraudCategoryItem(BaseModel):
    category: str
    count: int
    avg_score: float = Field(..., description="Mean fraud score (0-1)")


class FraudBreakdownResponse(BaseModel):
    """Distribution of fraud scores and the categories of flagged events."""

    window_hours: int
    threshold: float = Field(..., description="Fraud probability at or above which traffic is flagged")
    scored: int = Field(..., description="Predictions scored")
    flagged: int = Field(..., description="Predictions at or above the threshold")
    flagged_rate: float = Field(..., description="flagged / scored (%)")
    avg_fraud_probability: Optional[float] = Field(None, description="Mean fraud probability (0-1)")
    histogram: List[FraudScoreBucket] = Field(default_factory=list)
    categories: List[FraudCategoryItem] = Field(default_factory=list)


class RecommendedAdItem(BaseModel):
    ad_id: str
    category: Optional[str] = None
    count: int
    share: float = Field(..., description="Share of all recommendations (%)")
    avg_score: float = Field(..., description="Mean recommendation score (0-1)")


class RecommendationPerformanceResponse(BaseModel):
    """What the recommender has been serving and how confident it is."""

    window_hours: int
    total: int
    avg_score: Optional[float] = None
    distinct_users: int
    distinct_ads: int
    distinct_categories: int
    top_ad_share: float = Field(..., description="Share of recommendations going to the single most-recommended ad (%)")
    top_ads: List[RecommendedAdItem] = Field(default_factory=list)


class ShapFeatureItem(BaseModel):
    feature: str
    importance_pct: float = Field(..., description="Share of total absolute SHAP contribution (%)")
    mean_abs_shap: float
    mean_shap: float = Field(..., description="Signed mean: positive pushes click probability up")
    rows: int


class ShapImportanceResponse(BaseModel):
    """Global feature importance from real prediction-level SHAP rows."""

    window_hours: int
    explained_predictions: int
    features: List[ShapFeatureItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Phase E: comparison and scheduled exports
# ---------------------------------------------------------------------------

from pydantic import EmailStr  # noqa: E402


class ComparisonPeriod(BaseModel):
    start: str = Field(..., description="Inclusive start (UTC, ISO 8601)")
    end: str = Field(..., description="Exclusive end (UTC, ISO 8601)")


class ComparisonMetric(BaseModel):
    key: str
    label: str
    unit: str = Field(..., description="'%', 'count', 'ms' or 'score'")
    period_a: Optional[float] = None
    period_b: Optional[float] = None
    change: Optional[float] = Field(None, description="period_a - period_b")
    change_pct: Optional[float] = Field(None, description="(a - b) / b x 100; null when b is 0 or missing")
    higher_is_better: Optional[bool] = Field(None, description="Direction that counts as an improvement; null when neutral")


class ComparisonResponse(BaseModel):
    """Real KPIs for two periods side by side."""

    period_a: ComparisonPeriod
    period_b: ComparisonPeriod
    metrics: List[ComparisonMetric]


class ScheduleExportRequest(BaseModel):
    email: EmailStr
    day: Literal["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    format: Literal["CSV", "PDF", "Excel"]


class ScheduleExportResponse(BaseModel):
    schedule_id: int
    name: str
    frequency: str
    next_run: Optional[datetime] = None
    recipient_email: str
    export_format: str
    enabled: bool = True

class AnalyticsLiveSnapshot(BaseModel):
    """Everything the Analytics page renders, pushed as one frame on /ws/analytics/live.

    Each section reuses the matching REST response model. A section is null when its query
    failed for this tick, so one bad query never blanks the whole page.
    """

    overview: Optional[AnalyticsOverviewResponse] = None
    ctr_trend: Optional[CTRTrendResponse] = None
    click_distribution: Optional[ClickDistributionResponse] = None
    engagement: Optional[EngagementResponse] = None
    device_split: Optional[DeviceSplitResponse] = None
    top_ads: Optional[List[TopAdAnalyticsResponse]] = None
    ai_growth: Optional[AIGrowthPredictionResponse] = None
    user_interests: Optional[UserInterestResponse] = None
    conversion_funnel: Optional[ConversionFunnelResponse] = None
    placement_performance: Optional[PlacementPerformanceResponse] = None
    fraud_monitor: Optional[FraudMonitorResponse] = None
    campaign_performance: Optional[CampaignPerformanceResponse] = None
    terminal_logs: Optional[AnalyticsTerminalResponse] = None
    model_performance: Optional[ModelPerformanceResponse] = None
    fraud_breakdown: Optional[FraudBreakdownResponse] = None
    recommendation_performance: Optional[RecommendationPerformanceResponse] = None
    shap_importance: Optional[ShapImportanceResponse] = None
    model_intelligence: Optional[ModelIntelligenceResponse] = None
    ai_ad_decision: Optional[AIAdDecisionResponse] = None
    campaign_opportunities: Optional[CampaignOpportunityRadarResponse] = None
    timestamp: str = Field(..., description="Server time (UTC, ISO 8601) when the snapshot was built")