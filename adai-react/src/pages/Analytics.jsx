// src/pages/Analytics.jsx
// Orchestrator — composes all analytics sub-components, backed entirely by
// useAnalytics() + useAnalyticsWebSocket().

import { useState } from 'react'
import { getDateRange } from '@/utils/analyticsHelpers'
import { useAnalytics } from '@/hooks/useAnalytics'

// Layout / animation
import AnalyticsAnimations      from '@/components/analytics/AnalyticsAnimations'

// Sections
import LiveCTRPanel             from '@/components/analytics/LiveCTRPanel'
import ClickDistribution        from '@/components/analytics/ClickDistribution'
import AdPlacementPerformance   from '@/components/analytics/AdPlacementPerformance'
import FraudDetectionMonitor    from '@/components/analytics/FraudDetectionMonitor'
import CampaignPerformanceTable from '@/components/analytics/CampaignPerformanceTable'
import AnalyticsTerminal        from '@/components/analytics/AnalyticsTerminal'
import RecommendationPerformancePanel from '@/components/analytics/RecommendationPerformancePanel'
import ShapImportancePanel      from '@/components/analytics/ShapImportancePanel'
import CampaignOpportunityPanel from '@/components/analytics/CampaignOpportunityPanel'
import ShapExplainer            from '@/components/dashboard/ShapExplainer'
import InfraStatus              from '@/components/dashboard/InfraStatus'

// Local calendar date as YYYY-MM-DD, the format the API expects for start/end.
const toIsoDate = (date) =>
  `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`

const toRange = (preset) => {
  const { start, end } = getDateRange(preset)
  return { start: toIsoDate(start), end: toIsoDate(end) }
}

export default function Analytics() {
  const [dateRange] = useState(() => toRange('Last 30 Days'))

  // One hook call for the whole page: a single REST load + a single WebSocket feed every
  // section below, which only receive their slice as props.
  const {
    ctrTrend, clickDistribution, placementPerformance,
    fraudMonitor, campaignPerformance, terminalLogs,
    recommendationPerformance, shapImportance,
    modelIntelligence, aiAdDecision, campaignOpportunities,
    loading, error,
  } = useAnalytics(dateRange)

  // ── Render ─────────────────────────────────────────────────────────────────
  return (
    <div className="space-y-gutter">
      <AnalyticsAnimations />

      {/* Bento row 1: CTR chart + Click Distribution */}
      <div className="grid grid-cols-12 gap-gutter items-stretch">
        <LiveCTRPanel ctrTrend={ctrTrend} loading={loading} />
        <ClickDistribution clickDistribution={clickDistribution} loading={loading} error={error} />
      </div>

      {/* ======================================================
          ML INTELLIGENCE — live output of the CTR, fraud and recommendation models
      ====================================================== */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-gutter">
        <ShapExplainer aiAdDecision={aiAdDecision} loading={loading} error={null} />
        <InfraStatus modelIntelligence={modelIntelligence} loading={loading} error={null} />
        <CampaignOpportunityPanel opportunities={campaignOpportunities?.opportunities} loading={loading} />
      </div>

      <div className="grid grid-cols-12 gap-gutter items-stretch">
        <RecommendationPerformancePanel recommendationPerformance={recommendationPerformance} loading={loading} />
        <ShapImportancePanel shapImportance={shapImportance} loading={loading} />
      </div>

      {/* Ad Placement Performance */}
      <div className="grid grid-cols-12 gap-gutter">
        <AdPlacementPerformance placementPerformance={placementPerformance} loading={loading} error={error} />
      </div>

      {/* Fraud Detection Monitor */}
      <div className="grid grid-cols-12 gap-gutter">
        <FraudDetectionMonitor fraudMonitor={fraudMonitor} />
      </div>

      {/* Campaign Performance Table */}
      <CampaignPerformanceTable campaignPerformance={campaignPerformance} loading={loading} error={error} />

      {/* Terminal */}
      <AnalyticsTerminal terminalLogs={terminalLogs} />
    </div>
  )
}