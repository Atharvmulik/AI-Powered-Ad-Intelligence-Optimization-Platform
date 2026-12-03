/**
 * utils/systemHealthAdapters.js
 *
 * Pure functions that turn backend responses into what the System Health
 * components render.  No React, no timers, no randomness.
 *
 * Nothing here invents a value: whatever the backend could not measure is
 * shown as "—".
 */

import {
  BID_TARGET_MS,
  ML_TARGET_MS,
  LAG_TARGET_S,
} from '../constants/systemHealthUi'

export const DASH = '—'

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------

export const formatMs = (ms) => (ms >= 100 ? `${Math.round(ms)}ms` : `${ms.toFixed(1)}ms`)

const toDate = (iso) => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d
}

/** "17:35" in the viewer's own time zone. */
export const formatClock = (iso) => {
  const d = toDate(iso)
  return d ? d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : String(iso)
}

/** "17:35:12" in the viewer's own time zone. */
export const formatClockSeconds = (iso) => {
  const d = toDate(iso)
  return d ? d.toLocaleTimeString('en-GB', { hour12: false }) : String(iso)
}

/**
 * Percentage truncated (never rounded up), so 99.95% is not shown as 100%.
 * A reliability figure must not overstate itself.
 */
export const formatPct = (value, digits = 1) => {
  if (value >= 100) return '100'
  const factor = 10 ** digits
  return (Math.floor(value * factor + 1e-9) / factor).toFixed(digits)
}

export const formatEps = (eps) => {
  if (eps === null || eps === undefined) return DASH
  return eps >= 100 ? Math.round(eps).toLocaleString() : eps.toFixed(1)
}

// ---------------------------------------------------------------------------
// Service cards
// ---------------------------------------------------------------------------

const SERVICE_ICON = {
  'Core API': 'api',
  'Event Pipeline': 'sync_alt',
  'ML Inference': 'neurology',
  'Fraud Detection': 'security',
  'Recommendation Engine': 'recommend',
  'PostgreSQL': 'storage',
}

const STATUS_STYLE = {
  Healthy:  { borderColor: 'border-l-primary',         statusColor: 'text-green-400' },
  Degraded: { borderColor: 'border-l-tertiary',        statusColor: 'text-tertiary' },
  Down:     { borderColor: 'border-l-error',           statusColor: 'text-error' },
  Unknown:  { borderColor: 'border-l-outline-variant', statusColor: 'text-on-surface-variant' },
}

const ICON_COLOR = {
  Healthy: 'text-primary',
  Degraded: 'text-tertiary',
  Down: 'text-error',
  Unknown: 'text-on-surface-variant',
}

const MODEL_SERVICES = ['ML Inference', 'Fraud Detection', 'Recommendation Engine']
const UPTIME_SERVICES = ['Core API', 'Event Pipeline']
const MUTED = 'text-on-surface-variant'

/** ServiceHealthResponse -> props for <ServiceCard />. */
export function adaptServiceCard(s) {
  const status = STATUS_STYLE[s.status] ? s.status : 'Unknown'
  const hasLatency = s.latency_ms > 0
  const base = {
    title: s.service_name,
    icon: SERVICE_ICON[s.service_name] ?? 'dns',
    iconColor: ICON_COLOR[status],
    statusLabel: status,
    ...STATUS_STYLE[status],
  }
  const metricColor = status === 'Degraded' || status === 'Down' ? 'text-error' : ''

  if (MODEL_SERVICES.includes(s.service_name)) {
    return {
      ...base,
      metricLabel: 'P99 Latency',
      metricValue: hasLatency ? formatMs(s.latency_ms) : DASH,
      metricColor,
      subLabel: hasLatency ? `${formatPct(s.uptime, 1)}% of calls succeeded` : 'No recent calls',
      subColor: MUTED,
      alertText:
        hasLatency && s.latency_ms > ML_TARGET_MS
          ? `SLA BREACH: ${formatMs(s.latency_ms)} exceeds the ${ML_TARGET_MS}ms inference target`
          : undefined,
    }
  }

  if (UPTIME_SERVICES.includes(s.service_name)) {
    const kind = s.service_name === 'Event Pipeline' ? 'Decision' : 'Request'
    return {
      ...base,
      metricLabel: 'Uptime',
      metricValue: status === 'Unknown' ? DASH : `${formatPct(s.uptime, 2)}%`,
      metricColor,
      subLabel: hasLatency ? `${kind} P99 ${formatMs(s.latency_ms)}` : status === 'Unknown' ? 'No data' : undefined,
      subColor: MUTED,
    }
  }

  return {
    ...base,
    metricLabel: s.service_name === 'PostgreSQL' ? 'Query Time' : 'Latency',
    metricValue: hasLatency ? formatMs(s.latency_ms) : DASH,
    metricColor,
  }
}

// ---------------------------------------------------------------------------
// SLA badges
// ---------------------------------------------------------------------------

const SLA_STYLE = {
  OK:      { icon: 'check_circle', valueColor: 'text-green-400' },
  WARNING: { icon: 'warning',      valueColor: 'text-tertiary' },
  BREACH:  { icon: 'warning',      valueColor: 'text-error' },
  UNKNOWN: { icon: 'help',         valueColor: 'text-on-surface-variant' },
}

/** NFRBadgeResponse | null -> the three pills in the header. */
export function adaptNfrBadges(nfr) {
  const pill = (label, status, value) => {
    const key = SLA_STYLE[status] ? status : 'UNKNOWN'
    return { label, value: key === 'UNKNOWN' ? DASH : value, ...SLA_STYLE[key] }
  }
  return [
    pill(`Bid Response < ${BID_TARGET_MS}ms`, nfr?.bid_engine_status, nfr ? formatMs(nfr.bid_engine_sla) : DASH),
    pill(`ML Inference < ${ML_TARGET_MS}ms`, nfr?.ml_status, nfr ? formatMs(nfr.ml_sla) : DASH),
    pill(`Dashboard Lag < ${LAG_TARGET_S}s`, nfr?.dashboard_status, nfr ? `${nfr.dashboard_sla.toFixed(1)}s` : DASH),
  ]
}

// ---------------------------------------------------------------------------
// Latency chart
// ---------------------------------------------------------------------------

/**
 * LatencyTrendResponse[] -> { rows, series } for Recharts.
 * Any number of regions; the x-axis is the union of their timestamps.
 */
export function buildLatencyChart(latencyTrend) {
  const series = latencyTrend.map((r, i) => ({ key: `r${i}`, name: r.region }))
  const byTime = new Map()
  latencyTrend.forEach((r, i) =>
    r.timestamps.forEach((ts, j) => {
      const row = byTime.get(ts) ?? { ts }
      row[`r${i}`] = r.latency_p99_ms[j]
      byTime.set(ts, row)
    }),
  )
  const rows = [...byTime.values()]
    .sort((a, b) => new Date(a.ts) - new Date(b.ts))
    .map((row) => ({ ...row, time: formatClock(row.ts) }))
  return { rows, series }
}

// ---------------------------------------------------------------------------
// CPU and memory (from the WebSocket snapshot)
// ---------------------------------------------------------------------------

export function adaptCpu(liveData) {
  const cores = Array.isArray(liveData?.cpu_cores) ? liveData.cpu_cores : []
  if (cores.length === 0) return { available: false, percent: null, bars: [], peak: null, peakCore: null }
  const average = cores.reduce((sum, v) => sum + v, 0) / cores.length
  const peak = Math.max(...cores)
  return {
    available: true,
    percent: liveData.cpu_percent ?? average,
    bars: cores,
    peak,
    peakCore: cores.indexOf(peak),
  }
}

export function adaptMemory(liveData) {
  const total = liveData?.memory_total_gb
  if (!total) return { available: false }
  const used = liveData.memory_used_gb ?? 0
  const cached = liveData.memory_cached_gb ?? 0
  const free = Math.max(0, total - used - cached)
  // Pressure = memory that is not available to applications.
  const inUse = liveData.memory_available_gb != null ? total - liveData.memory_available_gb : used
  return {
    available: true,
    total,
    used,
    cached,
    free,
    hasCache: cached > 0,          // Windows does not report cached memory
    percent: Math.round((inUse / total) * 1000) / 10,
  }
}

// ---------------------------------------------------------------------------
// Throughput sparkline
// ---------------------------------------------------------------------------

/** Bar heights (%), scaled to the largest value in the window. */
export function sparklineHeights(values) {
  const max = Math.max(...values, 1)
  return values.map((v) => Math.max(4, (v / max) * 100))
}

// ---------------------------------------------------------------------------
// Audit log
// ---------------------------------------------------------------------------

const LEVEL_COLOR = {
  INFO: 'text-primary',
  WARN: 'text-tertiary',
  ERROR: 'text-error',
  TRACE: 'text-on-surface',
  RUNNING: 'text-green-400',
  SUCCESS: 'text-green-400',
}

/** The API returns newest first; a terminal reads oldest first. */
export function adaptAuditEntries(entries, maxLines) {
  return entries
    .slice()
    .reverse()
    .slice(-maxLines)
    .map((e, i) => ({
      key: `${e.timestamp}-${i}`,
      time: formatClockSeconds(e.timestamp),
      type: e.level,
      msg: e.message,
      color: LEVEL_COLOR[e.level] ?? 'text-on-surface',
    }))
}