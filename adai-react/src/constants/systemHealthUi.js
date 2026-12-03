/**
 * constants/systemHealthUi.js
 *
 * Display constants for the System Health page: SLA targets (PRD Section 6),
 * colour thresholds and chart settings.  Every number the page SHOWS comes
 * from the backend; nothing in this file is data.
 */

// SLA targets, used for labels and breach messages.
export const BID_TARGET_MS = 100
export const ML_TARGET_MS = 30
export const LAG_TARGET_S = 3
export const EVENTS_TARGET_EPS = 10_000

// Colour thresholds.
export const CPU_HIGH_THRESHOLD_PCT = 80
export const MEMORY_HIGH_THRESHOLD_PCT = 80

// Charts and terminal.
export const LATENCY_SLA_LIMIT_MS = BID_TARGET_MS
export const REGION_COLORS = ['#3b82f6', '#a855f7', '#22c55e', '#f59e0b']
export const SPARKLINE_POINTS = 30          // live samples kept for the throughput sparkline
export const AUDIT_LOG_MAX_LINES = 100