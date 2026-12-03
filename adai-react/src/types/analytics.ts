// src/types/analytics.ts

export interface PlacementPerformanceItem {
  placement: string;
  impressions: number;
  ctr: number;
  revenue: number;
  performance_percentage: number;
  is_best: boolean;
}

export interface PlacementPerformanceResponse {
  placements: PlacementPerformanceItem[];
}

// src/types/analytics.ts

export interface PlacementPerformanceItem {
  placement: string;
  impressions: number;
  ctr: number;
  revenue: number;
  performance_percentage: number;
  is_best: boolean;
}

export interface PlacementPerformanceResponse {
  placements: PlacementPerformanceItem[];
}

export interface OverviewResponse {
  active_users: number;
  events_per_second: number;
  avg_bid_latency: number;
  fraud_rate: number;
  previous_active_users: number;
  previous_events_per_second: number;
  previous_avg_bid_latency: number;
  previous_fraud_rate: number;
}
export interface DailyCtrPoint { day: string; ctr: number; impressions: number; }
export interface AiGrowthPredictionResponse {
  forecast_confidence?: 'Low' | 'Medium' | 'High';
  projected_ctr?: number | null;
  daily_ctr?: DailyCtrPoint[];
  prediction_accuracy: number;
  recommendation_score: number;
  fraud_probability: number;
  click_probability: number;
  growth_forecast: number;
  confidence: number;
  model_version: string;
}
// APPEND to src/types/analytics.ts

export interface TerminalLog {
  timestamp: string;
  message: string;
  type: string;
  status: string;
}

export interface AnalyticsTerminalResponse {
  logs: TerminalLog[];
}
// APPEND to src/types/analytics.ts

export interface CampaignPerformanceItem {
  campaign_name: string;
  advertiser: string;
  raw_clicks: number;
  fraud_filtered: number;
  effective_ctr: number;
  spend: number;
  roas: number;
  status: string;
}

export interface CampaignPerformanceResponse {
  campaigns: CampaignPerformanceItem[];
}

export interface ClickDistributionChannel {
  label: string;
  percentage: number;
  clicks: number;
}

export interface ClickDistributionResponse {
  total_clicks: number;
  channels: ClickDistributionChannel[];
}

// APPEND to src/types/analytics.ts

export interface ConversionFunnelResponse {
  impressions: number;
  clicks: number;
  conversions: number;
  revenue_events: number;
  click_rate: number;
  conversion_rate: number;
  revenue_rate: number;
  impression_drop: number;
  click_drop: number;
  conversion_drop: number;
}

// APPEND to src/types/analytics.ts

export interface DeviceItem {
  device_type: string;
  percentage: number;
  trend: 'up' | 'down' | 'neutral';
  trend_value: string;
}

export interface DeviceSplitResponse {
  devices: DeviceItem[];
}

export interface EngagementResponse {
  average_session_duration: number;
  bounce_rate: number;
  returning_users: number;
  engagement_score: number;
}

export interface FraudEventItem {
  timestamp: string;
  ip_address: string;
  fraud_score: number;
  category: string;
  action: string;
  severity: string;
}

export interface FraudMonitorResponse {
  blocked_today: number;
  flagged: number;
  clean: number;
  events: FraudEventItem[];
}
// APPEND to src/types/analytics.ts

export interface CTRTrendPoint {
  timestamp: string;
  ctr: number;
  predicted_ctr?: number | null;
  raw_ctr?: number | null;
  events?: number;
}

export interface CTRTrendResponse {
  current_ctr: number;
  current_raw_ctr?: number | null;
  current_predicted_ctr?: number | null;
  target_ctr: number;
  points: CTRTrendPoint[];
}

export interface ScheduleExportRequest {
  email: string;
  day: string;
  format: string;
}
// APPEND to src/types/analytics.ts

export interface TopAd {
  rank: number;
  campaign: string;
  brand: string;
  category: string;
  status: string;
  ctr: number;
  revenue: number;
}

export interface UserInterest {
  name: string;
  percentage: number;
}

export interface UserInterestResponse {
  interests: UserInterest[];
}

// One frame pushed on /ws/analytics/live. A section is null when its query failed for that tick.
// ── Phase D: ML panels ──────────────────────────────────────────────────────

export interface CalibrationBucket {
  bin_start: number;
  bin_end: number;
  mean_predicted: number;
  actual_rate: number;
  count: number;
}

export interface LatencyStats {
  sample_size: number;
  mean_ms: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
  target_ms: number;
  over_target_share: number | null;
}

export interface ModelPerformanceResponse {
  window_hours: number;
  sample_size: number;
  mean_predicted: number | null;
  actual_rate: number | null;
  brier_score: number | null;
  brier_baseline: number | null;
  brier_skill: number | null;
  auc: number | null;
  ece: number | null;
  calibration_accuracy: number | null;
  buckets: CalibrationBucket[];
  latency: LatencyStats;
}

export interface FraudScoreBucket {
  bin_start: number;
  bin_end: number;
  count: number;
}

export interface FraudCategoryItem {
  category: string;
  count: number;
  avg_score: number;
}

export interface FraudBreakdownResponse {
  window_hours: number;
  threshold: number;
  scored: number;
  flagged: number;
  flagged_rate: number;
  avg_fraud_probability: number | null;
  histogram: FraudScoreBucket[];
  categories: FraudCategoryItem[];
}

export interface RecommendedAdItem {
  ad_id: string;
  category: string | null;
  count: number;
  share: number;
  avg_score: number;
}

export interface RecommendationPerformanceResponse {
  window_hours: number;
  total: number;
  avg_score: number | null;
  distinct_users: number;
  distinct_ads: number;
  distinct_categories: number;
  top_ad_share: number;
  top_ads: RecommendedAdItem[];
}

export interface ShapFeatureItem {
  feature: string;
  importance_pct: number;
  mean_abs_shap: number;
  mean_shap: number;
  rows: number;
}

export interface ShapImportanceResponse {
  window_hours: number;
  explained_predictions: number;
  features: ShapFeatureItem[];
}

// Shared with the Dashboard: shapes come from its own schemas.
export interface ModelHealth {
  status?: string;
  [key: string]: unknown;
}

export interface ModelIntelligenceResponse {
  timestamp: string;
  ctr_model: ModelHealth;
  fraud_model: ModelHealth;
  recommendation_engine: ModelHealth;
}

export interface AIAdDecisionResponse {
  ad_id: string | null;
  campaign_id: number | null;
  campaign_name: string | null;
  ctr: number | null;
  ctr_change: number | null;
  fraud_risk: number | null;
  fraud_rate: number | null;
  conversion_rate: number | null;
  roas: number | null;
  decision: string;
  decision_score: number;
  recommended_action: string;
  reasons: string[];
  timestamp: string;
}

export interface CampaignOpportunityItem {
  campaign_id: number;
  campaign_name: string;
  status: string;
  priority: string;
  ctr: number | null;
  ctr_change: number | null;
  conversion_rate: number | null;
  fraud_rate: number | null;
  revenue: number;
  spend: number;
  roas: number | null;
  reason: string;
  recommended_action: string;
}

export interface CampaignOpportunityRadarResponse {
  timestamp: string;
  opportunities: CampaignOpportunityItem[];
}

// ── Phase E: date range, comparison and exports ──────────────────────────────

// Inclusive dates, YYYY-MM-DD (the server treats an end date as the whole day).
export interface AnalyticsRange {
  start: string;
  end: string;
}

export interface ExportParams extends Partial<AnalyticsRange> {
  sections?: string[];
}

export interface ComparisonPeriod {
  start: string;
  end: string;
}

export interface ComparisonMetric {
  key: string;
  label: string;
  unit: string;
  period_a: number | null;
  period_b: number | null;
  change: number | null;
  change_pct: number | null;
  higher_is_better: boolean | null;
}

export interface ComparisonResponse {
  period_a: ComparisonPeriod;
  period_b: ComparisonPeriod;
  metrics: ComparisonMetric[];
}

export interface ScheduleExportResponse {
  schedule_id: number;
  name: string;
  frequency: string;
  next_run: string | null;
  recipient_email: string;
  export_format: string;
  enabled: boolean;
}

export interface AnalyticsLiveSnapshot {
  overview: OverviewResponse | null;
  ctr_trend: CTRTrendResponse | null;
  click_distribution: ClickDistributionResponse | null;
  engagement: EngagementResponse | null;
  device_split: DeviceSplitResponse | null;
  top_ads: TopAd[] | null;
  ai_growth: AiGrowthPredictionResponse | null;
  user_interests: UserInterestResponse | null;
  conversion_funnel: ConversionFunnelResponse | null;
  placement_performance: PlacementPerformanceResponse | null;
  fraud_monitor: FraudMonitorResponse | null;
  campaign_performance: CampaignPerformanceResponse | null;
  terminal_logs: AnalyticsTerminalResponse | null;
  model_performance: ModelPerformanceResponse | null;
  fraud_breakdown: FraudBreakdownResponse | null;
  recommendation_performance: RecommendationPerformanceResponse | null;
  shap_importance: ShapImportanceResponse | null;
  model_intelligence: ModelIntelligenceResponse | null;
  ai_ad_decision: AIAdDecisionResponse | null;
  campaign_opportunities: CampaignOpportunityRadarResponse | null;
  timestamp: string;
}