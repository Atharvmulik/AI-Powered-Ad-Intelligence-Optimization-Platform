// src/types/campaigns.ts

export interface LiveChartPoint {
  time: string            // "HH:MM:SS" bucket label (UTC) from the backend
  ctr: number | null             // observed CTR %  (clicks / impressions); null when no impressions
  predicted_ctr?: number | null  // mean CTR-model prediction %
  fraud_rate: number | null      // fraud events / events %
  events: number
}

export interface LivePerformance {
  events_per_second: number
  active_users: number
  fraud_blocked_today: number
  avg_latency_ms: number
  /** current backend shape */
  chart_data?: LiveChartPoint[]
  /** legacy shape (kept so older payloads still render) */
  ctr_history?: number[]
  fraud_rate_history?: number[]
  timestamps?: string[]
}

export interface CampaignIntelligenceItem {
  campaign_id: number
  campaign_name: string
  raw_clicks: number
  clean_clicks: number
  fraud_filtered: number
  budget: number
  spend: number
  revenue?: number
  roas: number
  cpa: number
  status: string
  fraud_risk: string
  channel: string
  campaign_type: string
  bid_strategy?: string
  // additive ML / real-CTR fields
  impressions?: number
  actual_ctr?: number
  predicted_ctr?: number
  avg_fraud_probability?: number
}

export interface TopAd {
  ad_id: string
  campaign_name: string
  format: string
  category?: string
  ctr: number
  revenue: number
  campaign_id?: number
  impressions?: number
  clicks?: number
  fraud_clicks?: number
  predicted_ctr?: number
}

export interface Report {
  report_id: number
  title: string
  report_type: string
  pages: number
  size_mb: number
  file_path: string
  created_at: string
}

export interface ScheduledReport {
  schedule_id: number
  name: string
  frequency: string
  next_run: string
  enabled: boolean
}

export interface FraudEvent {
  event_id: number
  timestamp: string
  ip_address: string
  fraud_score: number
  fraud_category: string
  status: string
  severity: string
}

export interface FraudFeed {
  period: string
  events: FraudEvent[]
}

export interface FraudSummary {
  period?: string
  blocked: number
  precision: number
  recall: number
  budget_saved: number
  clean_percent: number
  suspicious_percent: number
  blocked_percent: number
  metrics_source?: 'offline_eval' | 'unavailable' | string
  window_hours?: number
  scored_events?: number
}

export interface PlacementAgentLog {
  action: string
  expected_reward: number
  episode: number
  created_at: string
}

/** Flat row the SHAP component groups by campaign (built by the service adapter). */
export interface ShapInsight {
  campaign_id: number
  campaign_name: string
  feature_name: string
  shap_value: number
  predicted_ctr: number
  auc_score: number | null
  source?: 'live' | 'seed' | string
}

export interface CTRModelInsight {
  status: string
  prediction_count: number
  average_prediction: number | null
  min_prediction: number | null
  max_prediction: number | null
}

export interface FraudModelInsight {
  status: string
  prediction_count: number
  average_risk: number | null
  min_risk: number | null
  max_risk: number | null
  high_risk_count: number
  critical_count: number
}

export interface RecommendationInsight {
  status: string
  recommendation_count: number
  unique_ads: number
  average_score: number | null
}

export interface LatencyInsight {
  average_ms: number | null
  p95_ms: number | null
}

export interface CampaignModelInsightItem {
  campaign_id: number
  campaign_name: string
  prediction_count: number
  avg_click_probability: number | null
  avg_fraud_probability: number | null
  high_risk_count: number
  avg_recommendation_score: number | null
  avg_latency_ms: number | null
}

export interface CampaignModelInsights {
  timestamp: string
  window_minutes: number
  ctr_model: CTRModelInsight
  fraud_model: FraudModelInsight
  recommendation_engine: RecommendationInsight
  latency: LatencyInsight
  campaigns: CampaignModelInsightItem[]
}

export interface WebSocketLivePayload {
  events_per_second: number
  active_users: number
  fraud_blocked_today: number
  avg_latency_ms: number
  timestamp: string
  // additive live ML fields
  ctr?: number | null
  predicted_ctr?: number | null
  fraud_rate?: number | null
  prediction_count_15m?: number
  high_risk_count_15m?: number
  p95_latency_ms?: number | null
}

export interface CampaignsState {
  loading: boolean
  error: string | null
  livePerformance: LivePerformance | null
  campaigns: CampaignIntelligenceItem[]
  topAds: TopAd[]
  reports: Report[]
  scheduledReports: ScheduledReport[]
  fraudFeed: FraudFeed | null
  fraudSummary: FraudSummary | null
  placementAgent: PlacementAgentLog[]
  shapInsights: ShapInsight[]
  modelInsights: CampaignModelInsights | null
}