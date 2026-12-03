// src/utils/ctrChartHelpers.js
// Pure helpers for the Live CTR chart (axis scaling, time labels, plain-English reading).
// Kept free of React so they can be tested on their own.

// A one-minute bucket with fewer events than this is too sparse to trust: a handful of rows can
// swing the CTR from 0% to 30%. Such points are drawn hollow and left out of the line.
export const MIN_EVENTS_PER_POINT = 20

const isNumber = (value) => typeof value === 'number' && Number.isFinite(value)

/** True when a point has enough events for its CTR to mean something. */
export const isReliable = (point) => !isNumber(point?.events) || point.events >= MIN_EVENTS_PER_POINT

/** Round the top of an axis up to a tidy number and return evenly spaced tick values from 0. */
export function niceScale(maxValue, targetTicks = 4) {
  const safeMax = isNumber(maxValue) && maxValue > 0 ? maxValue : 1
  const rough = safeMax / targetTicks
  const magnitude = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((s) => s >= rough) ?? 10 * magnitude
  const max = Math.ceil(safeMax / step - 1e-9) * step
  const ticks = []
  for (let value = 0; value <= max + step / 2; value += step) ticks.push(Number(value.toFixed(6)))
  return { max, step, ticks }
}

/** "14:05:30" or an ISO timestamp -> "14:05"; anything unreadable -> "". */
export function formatTimeLabel(value) {
  if (typeof value !== 'string') return ''
  const clock = value.match(/^(\d{2}):(\d{2})(?::\d{2})?$/)
  if (clock) return `${clock[1]}:${clock[2]}`
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? '' : parsed.toISOString().slice(11, 16)
}

/** Split points into runs of consecutive reliable points that have a value for ``key``. */
export function buildRuns(points, key) {
  const runs = []
  let current = []
  points.forEach((point, index) => {
    if (isReliable(point) && isNumber(point?.[key])) {
      current.push({ index, value: point[key] })
    } else if (current.length) {
      runs.push(current)
      current = []
    }
  })
  if (current.length) runs.push(current)
  return runs
}

const fmt = (value) => Number(value).toFixed(1)

/**
 * Plain-English reading of the chart: [{ tone: 'good' | 'warn' | 'info', text }].
 * ``current`` is the fraud-filtered CTR; ``raw`` and ``predicted`` are optional.
 */
export function describeCtr({ current, raw, predicted, target, points = [] }) {
  const lines = []
  if (isNumber(current) && isNumber(target)) {
    lines.push(
      current >= target
        ? { tone: 'good', text: `Real, fraud-filtered CTR is ${fmt(current)}%, above the ${fmt(target)}% target.` }
        : { tone: 'warn', text: `Real, fraud-filtered CTR is ${fmt(current)}%, below the ${fmt(target)}% target.` },
    )
  }
  if (isNumber(current) && isNumber(raw)) {
    const removed = raw - current
    lines.push(
      removed >= 0.05
        ? { tone: 'info', text: `Fraud filtering removes ${fmt(removed)} points: ${fmt(raw)}% raw becomes ${fmt(current)}% clean.` }
        : { tone: 'info', text: 'No fraud-flagged clicks in this window, so raw and filtered CTR match.' },
    )
  }
  if (isNumber(current) && isNumber(predicted)) {
    const gap = predicted - current
    if (Math.abs(gap) < 1) {
      lines.push({ tone: 'good', text: `The model's prediction (${fmt(predicted)}%) is close to what really happened.` })
    } else {
      lines.push({
        tone: 'warn',
        text: `The model predicts ${fmt(predicted)}% but users really clicked ${fmt(current)}%: it ${gap > 0 ? 'over' : 'under'}-predicts by ${fmt(Math.abs(gap))} points.`,
      })
    }
  }
  const trusted = points.filter((point) => isReliable(point) && isNumber(point?.ctr))
  if (trusted.length >= 6) {
    const third = Math.floor(trusted.length / 3)
    const mean = (rows) => rows.reduce((sum, row) => sum + row.ctr, 0) / rows.length
    const early = mean(trusted.slice(0, third))
    const late = mean(trusted.slice(-third))
    const change = early > 0 ? (late - early) / early : 0
    if (change > 0.15) lines.push({ tone: 'good', text: 'CTR is trending up over this window.' })
    else if (change < -0.15) lines.push({ tone: 'warn', text: 'CTR is trending down over this window.' })
    else lines.push({ tone: 'info', text: 'CTR is roughly flat over this window.' })
  }
  return lines
}