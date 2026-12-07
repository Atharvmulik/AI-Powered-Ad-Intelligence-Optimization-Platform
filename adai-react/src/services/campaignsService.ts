// src/services/campaignsService.ts

import api from '@/lib/api'
import type {
  LivePerformance,
  CampaignIntelligenceItem,
  TopAd,
  Report,
  ScheduledReport,
  FraudFeed,
  FraudSummary,
  PlacementAgentLog,
  ShapInsight,
  CampaignModelInsights,
} from '@/types/campaigns'

// ---------------------------------------------------------------------------
// Adapters — accept both the current backend shape and the older flat shape
// so the components never see a mismatch.
// ---------------------------------------------------------------------------

type Raw = Record<string, unknown>

function adaptCampaigns(data: unknown): CampaignIntelligenceItem[] {
  const list: Raw[] = Array.isArray(data)
    ? (data as Raw[])
    : Array.isArray((data as Raw | null)?.campaigns)
      ? ((data as Raw).campaigns as Raw[])
      : []
  return list.map((c) => ({
    ...(c as unknown as CampaignIntelligenceItem),
    campaign_name: String(c.campaign_name ?? c.name ?? `Campaign ${c.campaign_id}`),
    campaign_type: String(c.campaign_type ?? c.bid_strategy ?? ''),
  }))
}

function adaptShap(data: unknown): ShapInsight[] {
  const list: Raw[] = Array.isArray(data) ? (data as Raw[]) : []
  const out: ShapInsight[] = []
  for (const item of list) {
    if (Array.isArray(item.features)) {
      // grouped shape: { campaign_id, campaign_name, predicted_ctr, auc_score, features: [{feature, shap_value}] }
      for (const f of item.features as Raw[]) {
        out.push({
          campaign_id: Number(item.campaign_id),
          campaign_name: String(item.campaign_name ?? ''),
          feature_name: String(f.feature ?? f.feature_name ?? ''),
          shap_value: Number(f.shap_value ?? 0),
          predicted_ctr: Number(item.predicted_ctr ?? 0),
          auc_score: typeof item.auc_score === 'number' ? item.auc_score : null,
          source: typeof item.source === 'string' ? item.source : undefined,
        })
      }
    } else {
      out.push(item as unknown as ShapInsight) // already flat
    }
  }
  return out
}

export const campaignsService = {
  async getLivePerformance(): Promise<LivePerformance> {
    const res = await api.get<LivePerformance>('/campaigns/live-overview')
    return res.data
  },

  async getCampaignIntelligence(): Promise<CampaignIntelligenceItem[]> {
    const res = await api.get('/campaigns/intelligence')
    return adaptCampaigns(res.data)
  },

  async getTopAds(): Promise<TopAd[]> {
    const res = await api.get<TopAd[]>('/campaigns/top-ads')
    return Array.isArray(res.data) ? res.data : []
  },

  async getReports(): Promise<Report[]> {
    const res = await api.get<Report[]>('/campaigns/reports')
    return res.data
  },

  async getScheduledReports(): Promise<ScheduledReport[]> {
    const res = await api.get<ScheduledReport[]>('/campaigns/scheduled-reports')
    return res.data
  },

  async getFraudFeed(): Promise<FraudFeed> {
    const res = await api.get<FraudFeed>('/campaigns/fraud-feed')
    return res.data
  },

  async getFraudSummary(): Promise<FraudSummary> {
    const res = await api.get<FraudSummary>('/campaigns/fraud-summary')
    return res.data
  },

  async getPlacementAgentLogs(): Promise<PlacementAgentLog[]> {
    const res = await api.get<PlacementAgentLog[]>('/campaigns/placement-agent')
    return res.data
  },

  async getShapInsights(): Promise<ShapInsight[]> {
    const res = await api.get('/campaigns/shap-insights')
    return adaptShap(res.data)
  },

  async getModelInsights(): Promise<CampaignModelInsights> {
    const res = await api.get<CampaignModelInsights>('/campaigns/model-insights')
    return res.data
  },
}