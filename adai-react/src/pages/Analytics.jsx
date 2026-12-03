// src/pages/Analytics.jsx
// Orchestrator — composes all analytics sub-components, backed entirely by
// useAnalytics() + useAnalyticsWebSocket().

import { useState } from 'react'
import { getDateRange, generateToastId } from '@/utils/analyticsHelpers'
import { exportCSV, exportPDF, exportExcel, getComparison } from '@/services/analyticsService'
import { useAnalytics } from '@/hooks/useAnalytics'

// Layout / animation
import AnalyticsAnimations      from '@/components/analytics/AnalyticsAnimations'
import { ToastContainer }       from '@/components/analytics/Toast'

// Modals
import ComparePeriodModal       from '@/components/analytics/ComparePeriodModal'
import ScheduleExportModal      from '@/components/analytics/ScheduleExportModal'

// Sections
import AnalyticsKpiStrip        from '@/components/analytics/AnalyticsKpiStrip'
import AnalyticsToolbar         from '@/components/analytics/AnalyticsToolbar'
import LiveCTRPanel             from '@/components/analytics/LiveCTRPanel'
import ClickDistribution        from '@/components/analytics/ClickDistribution'
import DeviceSplit              from '@/components/analytics/DeviceSplit'
import AiGrowthPrediction       from '@/components/analytics/AiGrowthPrediction'
import UserInterests            from '@/components/analytics/UserInterests'
import ConversionFunnel         from '@/components/analytics/ConversionFunnel'
import AdPlacementPerformance   from '@/components/analytics/AdPlacementPerformance'
import DataExportConsole        from '@/components/analytics/DataExportConsole'
import FraudDetectionMonitor    from '@/components/analytics/FraudDetectionMonitor'
import CampaignPerformanceTable from '@/components/analytics/CampaignPerformanceTable'
import AnalyticsTerminal        from '@/components/analytics/AnalyticsTerminal'
import ModelPerformancePanel    from '@/components/analytics/ModelPerformancePanel'
import FraudBreakdownPanel      from '@/components/analytics/FraudBreakdownPanel'
import RecommendationPerformancePanel from '@/components/analytics/RecommendationPerformancePanel'
import ShapImportancePanel      from '@/components/analytics/ShapImportancePanel'
import CampaignOpportunityPanel from '@/components/analytics/CampaignOpportunityPanel'
import ComparisonPanel          from '@/components/analytics/ComparisonPanel'
import ShapExplainer            from '@/components/dashboard/ShapExplainer'
import InfraStatus              from '@/components/dashboard/InfraStatus'
import AiOutlookChart           from '@/components/analytics/AiOutlookChart'

const INITIAL_EXPORT_SELECTIONS = {
  'Campaign Performance Metrics':    true,
  'Audience Demographic Data':       true,
  'Fraud Detection Log (Detailed)':  false,
  'AI Forecasting & Trends':         true,
}

// Local calendar date as YYYY-MM-DD, the format the API expects for start/end.
const toIsoDate = (date) =>
  `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`

const toRange = (preset) => {
  const { start, end } = getDateRange(preset)
  return { start: toIsoDate(start), end: toIsoDate(end) }
}

export default function Analytics() {
  // ── Date range state (read by the data hook below) ─────────────────────────
  const [dateRangePreset,   setDateRangePreset]   = useState('Last 30 Days')
  const [dateRangeDisplay,  setDateRangeDisplay]  = useState(() => getDateRange('Last 30 Days').display)
  const [dateRange,         setDateRange]         = useState(() => toRange('Last 30 Days'))

  // One hook call for the whole page: a single REST load + a single WebSocket feed every
  // section below, which only receive their slice as props.
  const {
    overview, ctrTrend, clickDistribution, deviceSplit,
    aiGrowthPrediction, userInterests, conversionFunnel, placementPerformance,
    fraudMonitor, campaignPerformance, terminalLogs,
    modelPerformance, fraudBreakdown, recommendationPerformance, shapImportance,
    modelIntelligence, aiAdDecision, campaignOpportunities,
    loading, error, isConnected,
  } = useAnalytics(dateRange)

  // ── Toast state ────────────────────────────────────────────────────────────
  const [toasts, setToasts] = useState([])
  const addToast = (type, message) => {
    const id = generateToastId()
    setToasts(prev => [...prev, { id, type, message }])
  }
  const removeToast = (id) => setToasts(prev => prev.filter(t => t.id !== id))

  // ── Modal state ────────────────────────────────────────────────────────────
  const [isCompareOpen,         setIsCompareOpen]         = useState(false)
  const [isScheduleOpen,        setIsScheduleOpen]        = useState(false)
  const [comparePeriodBPreset,  setComparePeriodBPreset]  = useState('Last 7 Days')
  const [comparison,           setComparison]           = useState(null)
  const [comparisonLoading,    setComparisonLoading]    = useState(false)

  // ── Schedule form state ────────────────────────────────────────────────────
  const [scheduleEmail,   setScheduleEmail]   = useState('')
  const [scheduleDay,     setScheduleDay]     = useState('Monday')
  const [scheduleFormat,  setScheduleFormat]  = useState('CSV')

  // ── Export checkboxes ──────────────────────────────────────────────────────
  const [selectedExports, setSelectedExports] = useState(INITIAL_EXPORT_SELECTIONS)

  // ── Handlers ───────────────────────────────────────────────────────────────

  const handleDatePresetSelect = (preset) => {
    if (preset === 'Custom Range') { addToast('info', 'Custom range coming soon!'); return }
    const range = getDateRange(preset)
    setDateRangePreset(preset)
    setDateRangeDisplay(range.display)
    setDateRange(toRange(preset))
  }

  const handleCompare = async () => {
    setIsCompareOpen(false)
    setComparisonLoading(true)
    try {
      const result = await getComparison(toRange(dateRangePreset), toRange(comparePeriodBPreset))
      setComparison({
        ...result,
        labelA: dateRangePreset,
        labelB: comparePeriodBPreset,
        displayA: dateRangeDisplay,
        displayB: getDateRange(comparePeriodBPreset).display,
      })
      addToast('success', `Comparison ready: ${dateRangePreset} vs ${comparePeriodBPreset}`)
    } catch {
      addToast('error', 'Could not compare these periods. Please try again.')
    } finally {
      setComparisonLoading(false)
    }
  }

  // Period and ticked sections for an export; null (with a message) when nothing is ticked.
  const buildExportParams = () => {
    const sections = Object.entries(selectedExports).filter(([, on]) => on).map(([label]) => label)
    if (sections.length === 0) {
      addToast('error', 'Select at least one export section.')
      return null
    }
    return { ...dateRange, sections }
  }

  // Called by the schedule modal once the schedule has been stored.
  const handleScheduleSaved = () => {
    addToast('success', `Weekly ${scheduleFormat} export saved for ${scheduleEmail} (every ${scheduleDay}).`)
    setScheduleEmail('')
  }

  const handleExportCSV = async () => {
    const params = buildExportParams()
    if (!params) return
    try {
      await exportCSV(params)
      addToast('success', 'CSV exported successfully!')
    } catch {
      addToast('error', 'CSV export failed. Please try again.')
    }
  }

  const handleExportPDF = async () => {
    const params = buildExportParams()
    if (!params) return
    try {
      addToast('info', 'PDF export in progress...')
      await exportPDF(params)
      addToast('success', 'PDF exported successfully!')
    } catch {
      addToast('error', 'PDF export failed. Please try again.')
    }
  }

  const handleExportExcel = async () => {
    const params = buildExportParams()
    if (!params) return
    try {
      addToast('info', 'Excel export in progress...')
      await exportExcel(params)
      addToast('success', 'Excel exported successfully!')
    } catch {
      addToast('error', 'Excel export failed. Please try again.')
    }
  }

  const handleCopyLink = () => {
    navigator.clipboard.writeText(window.location.href)
    addToast('success', 'Dashboard link copied to clipboard!')
  }

  const handleExportCheckboxChange = (label) => {
    setSelectedExports(prev => ({ ...prev, [label]: !prev[label] }))
  }

  // ── Render ─────────────────────────────────────────────────────────────────
  return (
    <div className="space-y-gutter">
      <AnalyticsAnimations />
      <ToastContainer toasts={toasts} onDismiss={removeToast} />

      {/* Modals */}
      <ComparePeriodModal
        isOpen={isCompareOpen}
        onClose={() => setIsCompareOpen(false)}
        onCompare={handleCompare}
        currentRangeDisplay={dateRangeDisplay}
        comparePeriodBPreset={comparePeriodBPreset}
        onComparePeriodBChange={setComparePeriodBPreset}
      />
      <ScheduleExportModal
        isOpen={isScheduleOpen}
        onClose={() => setIsScheduleOpen(false)}
        onSaved={handleScheduleSaved}
        email={scheduleEmail}
        onEmailChange={setScheduleEmail}
        day={scheduleDay}
        onDayChange={setScheduleDay}
        format={scheduleFormat}
        onFormatChange={setScheduleFormat}
      />

      {/* KPI strip */}
      <AnalyticsKpiStrip overview={overview} />

      {/* Toolbar */}
      <AnalyticsToolbar
        isConnected={isConnected}
        dateRangeDisplay={dateRangeDisplay}
        dateRangePreset={dateRangePreset}
        onDatePresetSelect={handleDatePresetSelect}
        onCompareOpen={() => setIsCompareOpen(true)}
        onExportCSV={handleExportCSV}
        onExportPDF={handleExportPDF}
        onExportExcel={handleExportExcel}
        onCopyLink={handleCopyLink}
      />

      {/* Period comparison (after "Compare") */}
      {comparisonLoading && <p className="text-xs text-on-surface-variant">Comparing periods…</p>}
      <ComparisonPanel comparison={comparison} onClear={() => setComparison(null)} />

      {/* Bento row 1: CTR chart + Click Distribution */}
      <div className="grid grid-cols-12 gap-gutter items-stretch">
        <LiveCTRPanel ctrTrend={ctrTrend} loading={loading} />
        <ClickDistribution clickDistribution={clickDistribution} loading={loading} error={error} />
      </div>

      {/* Bento row 2: Device Split + Conversion Funnel */}
      <div className="grid grid-cols-12 gap-gutter items-stretch">
        <DeviceSplit deviceSplit={deviceSplit} loading={loading} error={error} />
        <ConversionFunnel conversionFunnel={conversionFunnel} loading={loading} error={error} />
      </div>

      {/* Row 3: AI Growth + User Interests */}
      <div className="grid grid-cols-12 gap-gutter">
        <AiGrowthPrediction aiGrowthPrediction={aiGrowthPrediction} modelPerformance={modelPerformance} fraudBreakdown={fraudBreakdown} shapImportance={shapImportance} loading={loading} error={error} />
        <UserInterests userInterests={userInterests} loading={loading} error={error} />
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
        <ModelPerformancePanel modelPerformance={modelPerformance} loading={loading} />
        <FraudBreakdownPanel fraudBreakdown={fraudBreakdown} loading={loading} />
      </div>

      <div className="grid grid-cols-12 gap-gutter items-stretch">
        <RecommendationPerformancePanel recommendationPerformance={recommendationPerformance} loading={loading} />
        <ShapImportancePanel shapImportance={shapImportance} loading={loading} />
      </div>

      {/* Ad Placement Performance */}
      <div className="grid grid-cols-12 gap-gutter">
        <AdPlacementPerformance placementPerformance={placementPerformance} loading={loading} error={error} />
      </div>

      {/* Data Export Console + Fraud Detection */}
      <div className="grid grid-cols-12 gap-gutter">
        <DataExportConsole
          selectedExports={selectedExports}
          onCheckboxChange={handleExportCheckboxChange}
          onScheduleOpen={() => setIsScheduleOpen(true)}
          onExportCSV={handleExportCSV}
          onExportPDF={handleExportPDF}
          onExportExcel={handleExportExcel}
        />
        <FraudDetectionMonitor fraudMonitor={fraudMonitor} />
      </div>

      {/* Campaign Performance Table */}
      <CampaignPerformanceTable campaignPerformance={campaignPerformance} loading={loading} error={error} />

      {/* Terminal */}
      <AnalyticsTerminal terminalLogs={terminalLogs} />
    </div>
  )
}