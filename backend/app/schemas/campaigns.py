"""
Pydantic v2 schemas for the Campaigns module.

All response models are typed, validated, and serialization-ready.
Designed for direct use as FastAPI response_model targets.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated
from typing import List, Optional

from pydantic import AfterValidator, BaseModel, Field, ConfigDict


# ---------------------------------------------------------------------------
# Shared / primitives
# ---------------------------------------------------------------------------



def _ensure_utc(value: datetime) -> datetime:
    """The timestamp columns hold naive UTC values; tag them so JSON carries a +00:00 offset
    and browsers do not read them as local time."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


UTCDateTime = Annotated[datetime, AfterValidator(_ensure_utc)]

class ChartDataPoint(BaseModel):
    """A single time-bucketed metric snapshot for the live chart."""

    model_config = ConfigDict(from_attributes=True)

    time: str = Field(..., description="HH:MM:SS bucket label")
    ctr: Optional[float] = Field(default=None, description="Observed CTR for this bucket (%) = clicks / impressions; null when there were no impressions")
    fraud_rate: Optional[float] = Field(default=None, description="Fraud events / events in this bucket (%)")
    events: int = Field(..., description="Total events recorded in this bucket")
    predicted_ctr: Optional[float] = Field(default=None, description="Mean CTR-model prediction for this bucket (%)")


# ---------------------------------------------------------------------------
# 1. Live Overview
# ---------------------------------------------------------------------------


class LiveOverviewResponse(BaseModel):
    """Aggregated real-time platform KPIs."""

    model_config = ConfigDict(from_attributes=True)

    events_per_second: float = Field(..., description="Derived from click_events frequency")
    active_users: int = Field(..., description="Users active in the last 15 minutes")
    fraud_blocked_today: int = Field(..., description="Fraud events with status=Blocked today")
    avg_latency_ms: float = Field(..., description="Average ML inference latency (ms)")
    chart_data: List[ChartDataPoint] = Field(
        default_factory=list, description="Last 20 time buckets"
    )


# ---------------------------------------------------------------------------
# 2. Campaign Intelligence
# ---------------------------------------------------------------------------


class CampaignCardResponse(BaseModel):
    """Per-campaign aggregated intelligence card."""

    model_config = ConfigDict(from_attributes=True)

    campaign_id: int
    name: str
    budget: float
    spend: float
    revenue: float
    roas: float = Field(..., description="Return on Ad Spend = revenue / spend")
    cpa: float = Field(..., description="Cost Per Acquisition = spend / conversions")
    raw_clicks: int
    clean_clicks: int
    fraud_filtered: int
    fraud_risk: str = Field(..., description="LOW | MEDIUM | HIGH")
    channel: str = Field(default="Programmatic", description="Ad channel / DSP")
    bid_strategy: str = Field(default="Target ROAS")
    status: str = Field(..., description="ACTIVE | PAUSED | COMPLETED")
    # --- additive ML / real-CTR fields (defaults keep older clients working) ---
    impressions: int = Field(default=0, description="Impression events (clicked = false)")
    actual_ctr: float = Field(default=0.0, description="Observed CTR % = clicks / impressions")
    predicted_ctr: float = Field(default=0.0, description="Mean CTR-model prediction (%)")
    avg_fraud_probability: float = Field(
        default=0.0, description="Mean fraud-model probability across predictions (%)"
    )


class CampaignIntelligenceResponse(BaseModel):
    """Wrapper for the list of campaign intelligence cards."""

    model_config = ConfigDict(from_attributes=True)

    campaigns: List[CampaignCardResponse]


# ---------------------------------------------------------------------------
# 3. Top Performing Ads
# ---------------------------------------------------------------------------


class TopAdResponse(BaseModel):
    """Top ad ranked by CTR."""

    model_config = ConfigDict(from_attributes=True)

    ad_id: str
    campaign_name: str
    format: str
    category: str
    ctr: float = Field(..., description="Observed CTR % = clicks / impressions")
    revenue: float = Field(
        ..., description="Campaign revenue allocated by this ad's share of clean clicks (estimate)"
    )
    # --- additive fields (defaults keep older clients working) ---
    campaign_id: Optional[int] = None
    impressions: int = 0
    clicks: int = 0
    fraud_clicks: int = 0
    predicted_ctr: float = Field(default=0.0, description="Mean CTR-model prediction (%)")


# ---------------------------------------------------------------------------
# 4. Reports Center
# ---------------------------------------------------------------------------


class ReportResponse(BaseModel):
    """A generated report record."""

    model_config = ConfigDict(from_attributes=True)

    report_id: int
    title: str
    report_type: str
    pages: int
    size_mb: float
    file_path: str
    created_at: UTCDateTime


# ---------------------------------------------------------------------------
# 5. Scheduled Reports
# ---------------------------------------------------------------------------


class ScheduledReportResponse(BaseModel):
    """A scheduled report definition."""

    model_config = ConfigDict(from_attributes=True)

    schedule_id: int
    name: str
    frequency: str = Field(..., description="Daily | Weekly | Monthly")
    next_run: UTCDateTime
    enabled: bool
    created_at: UTCDateTime


# ---------------------------------------------------------------------------
# 6. Fraud Detection Feed
# ---------------------------------------------------------------------------




class FraudFeedItemResponse(BaseModel):
    """A single fraud event entry."""

    model_config = ConfigDict(from_attributes=True)

    event_id: int
    timestamp: UTCDateTime
    ip_address: str
    fraud_score: float = Field(..., ge=0.0, le=1.0)
    fraud_category: str
    status: str
    severity: str = Field(..., description="Low | Medium | High | Critical")


class FraudFeedResponse(BaseModel):
    """Fraud feed response with period metadata."""

    model_config = ConfigDict(from_attributes=True)

    period: str = Field(
        ...,
        description="today | last_24_hours | last_7_days"
    )

    events: List[FraudFeedItemResponse]


# ---------------------------------------------------------------------------
# 7. Fraud Summary
# ---------------------------------------------------------------------------


class FraudSummaryResponse(BaseModel):
    """Aggregated fraud analytics for the current day."""

    model_config = ConfigDict(from_attributes=True)

    blocked: int
    precision: float = Field(..., description="Fraud model precision (%)")
    recall: float = Field(..., description="Fraud model recall (%)")
    budget_saved: float = Field(..., description="Estimated ad spend protected ($)")
    clean_percent: float
    suspicious_percent: float
    blocked_percent: float
    # --- additive fields (defaults keep older clients working) ---
    metrics_source: str = Field(
        default="unavailable",
        description="offline_eval when precision / recall come from the saved evaluation file, else unavailable",
    )
    window_hours: int = Field(default=24, description="Lookback window for the percentages")
    scored_events: int = Field(default=0, description="Events scored by the fraud model in the window")


# ---------------------------------------------------------------------------
# 8. Smart Placement Agent
# ---------------------------------------------------------------------------


class PlacementLogResponse(BaseModel):
    """A single RL agent placement log entry."""

    model_config = ConfigDict(from_attributes=True)

    action: str
    expected_reward: float = Field(..., description="Expected reward from agent")
    episode: int
    created_at: UTCDateTime


class PlacementAgentResponse(BaseModel):
    """Smart placement agent status and recent decision log."""

    model_config = ConfigDict(from_attributes=True)

    algorithm: str = Field(default="PPO", description="RL algorithm in use")
    logs: List[PlacementLogResponse]
    next_update_seconds: int = Field(..., description="Seconds until next model update")


# ---------------------------------------------------------------------------
# Additional WS and ML models
# ---------------------------------------------------------------------------


class CampaignChartUpdate(BaseModel):
    """Single chart data point pushed via WebSocket."""

    model_config = ConfigDict(from_attributes=True)

    time: str
    ctr: Optional[float] = None
    fraud_rate: Optional[float] = None
    events: int
    predicted_ctr: Optional[float] = None


class CampaignLiveUpdate(BaseModel):
    """Lightweight live overview payload for WebSocket pushes."""

    model_config = ConfigDict(from_attributes=True)

    events_per_second: float
    active_users: int
    fraud_blocked_today: int
    avg_latency_ms: float
    timestamp: str = Field(..., description="ISO 8601 timestamp of the update")
    # --- additive live ML fields (last minute / last 15 minutes) ---
    ctr: Optional[float] = Field(default=None, description="Observed CTR over the last minute (%); null when no impressions")
    predicted_ctr: Optional[float] = Field(default=None, description="Mean predicted CTR over the last minute (%); null when no events")
    fraud_rate: Optional[float] = Field(default=None, description="Fraud events / events over the last minute (%); null when no events")
    prediction_count_15m: int = Field(default=0, description="ML predictions in the last 15 minutes")
    high_risk_count_15m: int = Field(default=0, description="Predictions with fraud probability >= 0.5 in the last 15 minutes")
    p95_latency_ms: Optional[float] = Field(default=None, description="p95 inference latency, last 15 minutes (ms)")


class FraudFeedUpdate(BaseModel):
    """Single fraud event used by WebSocket feed (matches FraudFeedResponse)."""

    model_config = ConfigDict(from_attributes=True)

    event_id: int
    timestamp: UTCDateTime
    ip_address: str
    fraud_score: float
    fraud_category: str
    status: str
    severity: str


class SHAPFeatureResponse(BaseModel):
    """A single SHAP feature contribution entry."""

    model_config = ConfigDict(from_attributes=True)

    feature: str
    shap_value: float


class SHAPCampaignResponse(BaseModel):
    """Per-campaign SHAP aggregation for ML insights."""

    model_config = ConfigDict(from_attributes=True)

    campaign_id: int
    campaign_name: str
    predicted_ctr: float
    auc_score: Optional[float] = Field(
        default=None, description="Offline AUC if known; null for live-derived rows"
    )
    features: List[SHAPFeatureResponse]
    source: str = Field(default="live", description="live | seed")



# ---------------------------------------------------------------------------
# 10. Campaign Model Insights (CTR / fraud / recommendation health)
# ---------------------------------------------------------------------------


class CTRModelInsight(BaseModel):
    """Health of the CTR model over the live window (probabilities are 0-1)."""

    model_config = ConfigDict(from_attributes=True)

    status: str = Field(..., description="healthy | no_data")
    prediction_count: int
    average_prediction: Optional[float] = None
    min_prediction: Optional[float] = None
    max_prediction: Optional[float] = None


class FraudModelInsight(BaseModel):
    """Health of the fraud model over the live window (risks are 0-1)."""

    model_config = ConfigDict(from_attributes=True)

    status: str = Field(..., description="healthy | no_data")
    prediction_count: int
    average_risk: Optional[float] = None
    min_risk: Optional[float] = None
    max_risk: Optional[float] = None
    high_risk_count: int = Field(0, description="fraud_probability >= 0.5")
    critical_count: int = Field(0, description="fraud_probability >= 0.9")


class RecommendationInsight(BaseModel):
    """Health of the recommendation engine over the live window."""

    model_config = ConfigDict(from_attributes=True)

    status: str = Field(..., description="healthy | no_data")
    recommendation_count: int
    unique_ads: int
    average_score: Optional[float] = None


class LatencyInsight(BaseModel):
    """End-to-end ML inference latency over the live window (ms)."""

    model_config = ConfigDict(from_attributes=True)

    average_ms: Optional[float] = None
    p95_ms: Optional[float] = None


class CampaignModelInsightItem(BaseModel):
    """Per-campaign ML behaviour over the live window."""

    model_config = ConfigDict(from_attributes=True)

    campaign_id: int
    campaign_name: str
    prediction_count: int
    avg_click_probability: Optional[float] = None
    avg_fraud_probability: Optional[float] = None
    high_risk_count: int = 0
    avg_recommendation_score: Optional[float] = None
    avg_latency_ms: Optional[float] = None


class CampaignModelInsightsResponse(BaseModel):
    """Live ML intelligence for the Campaigns page."""

    model_config = ConfigDict(from_attributes=True)

    timestamp: UTCDateTime
    window_minutes: int
    ctr_model: CTRModelInsight
    fraud_model: FraudModelInsight
    recommendation_engine: RecommendationInsight
    latency: LatencyInsight
    campaigns: List[CampaignModelInsightItem] = Field(default_factory=list)