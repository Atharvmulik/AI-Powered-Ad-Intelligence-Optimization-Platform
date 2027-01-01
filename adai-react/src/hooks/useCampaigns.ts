// src/hooks/useCampaigns.ts

import { useState, useCallback, useRef } from 'react'
import { campaignsService } from '@/services/campaignsService'
import type {
  CampaignsState,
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

const initialState: CampaignsState = {
  loading: false,
  error: null,
  livePerformance: null,
  campaigns: [],
  topAds: [],
  reports: [],
  scheduledReports: [],
  fraudFeed: null,
  fraudSummary: null,
  placementAgent: [],
  shapInsights: [],
  modelInsights: null,
}

export function useCampaigns() {
  const [state, setState] = useState<CampaignsState>(initialState)
  const fastInFlight = useRef(false)
  const slowInFlight = useRef(false)

  const fetchAll = useCallback(async () => {
    setState(prev => ({ ...prev, loading: true, error: null }))
    try {
      const [
        livePerformanceResult,
        campaignsResult,
        topAdsResult,
        reportsResult,
        scheduledReportsResult,
        fraudFeedResult,
        fraudSummaryResult,
        placementAgentResult,
        shapInsightsResult,
        modelInsightsResult,
      ] = await Promise.allSettled([
        campaignsService.getLivePerformance(),
        campaignsService.getCampaignIntelligence(),
        campaignsService.getTopAds(),
        campaignsService.getReports(),
        campaignsService.getScheduledReports(),
        campaignsService.getFraudFeed(),
        campaignsService.getFraudSummary(),
        campaignsService.getPlacementAgentLogs(),
        campaignsService.getShapInsights(),
        campaignsService.getModelInsights(),
      ] as const)

      const errors: string[] = []

      const livePerformance: LivePerformance | null = livePerformanceResult.status === 'fulfilled' ? livePerformanceResult.value : null
      if (livePerformanceResult.status === 'rejected') errors.push(livePerformanceResult.reason?.message || 'livePerformance')

      const campaigns: CampaignIntelligenceItem[] = campaignsResult.status === 'fulfilled' ? campaignsResult.value : []
      if (campaignsResult.status === 'rejected') errors.push(campaignsResult.reason?.message || 'campaigns')

      const topAds: TopAd[] = topAdsResult.status === 'fulfilled' ? topAdsResult.value : []
      if (topAdsResult.status === 'rejected') errors.push(topAdsResult.reason?.message || 'topAds')

      const reports: Report[] = reportsResult.status === 'fulfilled' ? reportsResult.value : []
      if (reportsResult.status === 'rejected') errors.push(reportsResult.reason?.message || 'reports')

      const scheduledReports: ScheduledReport[] = scheduledReportsResult.status === 'fulfilled' ? scheduledReportsResult.value : []
      if (scheduledReportsResult.status === 'rejected') errors.push(scheduledReportsResult.reason?.message || 'scheduledReports')

      const fraudFeed: FraudFeed | null = fraudFeedResult.status === 'fulfilled' ? fraudFeedResult.value : null
      if (fraudFeedResult.status === 'rejected') errors.push(fraudFeedResult.reason?.message || 'fraudFeed')

      const fraudSummary: FraudSummary | null = fraudSummaryResult.status === 'fulfilled' ? fraudSummaryResult.value : null
      if (fraudSummaryResult.status === 'rejected') errors.push(fraudSummaryResult.reason?.message || 'fraudSummary')

      const placementAgent: PlacementAgentLog[] = placementAgentResult.status === 'fulfilled' ? placementAgentResult.value : []
      if (placementAgentResult.status === 'rejected') errors.push(placementAgentResult.reason?.message || 'placementAgent')

      const shapInsights: ShapInsight[] = shapInsightsResult.status === 'fulfilled' ? shapInsightsResult.value : []
      if (shapInsightsResult.status === 'rejected') errors.push(shapInsightsResult.reason?.message || 'shapInsights')

      // Optional panel: a failure here must not replace the whole page with an error.
      const modelInsights: CampaignModelInsights | null = modelInsightsResult.status === 'fulfilled' ? modelInsightsResult.value : null

      setState({
        loading: false,
        error: errors.length ? `Some data failed to load: ${errors.join('; ')}` : null,
        livePerformance,
        campaigns,
        topAds,
        reports,
        scheduledReports,
        fraudFeed,
        fraudSummary,
        placementAgent,
        shapInsights,
        modelInsights,
      })
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Failed to load campaign data'
      setState(prev => ({ ...prev, loading: false, error: message }))
    }
  }, [])

  /**
   * Silent refresh (no loading flag, no error banner, keeps previous data on failure).
   * Fast tier — live performance and light queries over the last minutes.
   */
  const refreshFast = useCallback(async () => {
    if (fastInFlight.current) return
    fastInFlight.current = true
    try {
      const [livePerformance, feed, summary, insights] = await Promise.allSettled([
        campaignsService.getLivePerformance(),
        campaignsService.getFraudFeed(),
        campaignsService.getFraudSummary(),
        campaignsService.getModelInsights(),
      ] as const)
      setState(prev => ({
        ...prev,
        livePerformance: livePerformance.status === 'fulfilled' ? livePerformance.value : prev.livePerformance,
        fraudFeed: feed.status === 'fulfilled' ? feed.value : prev.fraudFeed,
        fraudSummary: summary.status === 'fulfilled' ? summary.value : prev.fraudSummary,
        modelInsights: insights.status === 'fulfilled' ? insights.value : prev.modelInsights,
      }))
    } finally {
      fastInFlight.current = false
    }
  }, [])

  /**
   * Silent refresh — slow tier: all-time aggregates (campaign cards, top ads, SHAP).
   */
  const refreshSlow = useCallback(async () => {
    if (slowInFlight.current) return
    slowInFlight.current = true
    try {
      const [campaigns, topAds, shap] = await Promise.allSettled([
        campaignsService.getCampaignIntelligence(),
        campaignsService.getTopAds(),
        campaignsService.getShapInsights(),
      ] as const)
      setState(prev => ({
        ...prev,
        campaigns: campaigns.status === 'fulfilled' ? campaigns.value : prev.campaigns,
        topAds: topAds.status === 'fulfilled' ? topAds.value : prev.topAds,
        shapInsights: shap.status === 'fulfilled' ? shap.value : prev.shapInsights,
      }))
    } finally {
      slowInFlight.current = false
    }
  }, [])

  return { ...state, refetch: fetchAll, refreshFast, refreshSlow }
}