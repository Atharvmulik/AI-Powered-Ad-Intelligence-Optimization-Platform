// src/components/campaigns/CampaignChartTooltip.jsx
// Custom tooltip for the CTR vs Fraud Rate line chart.
// Must be declared outside any component to avoid 'cannot create components during render'.

const fmtPct = (v) => (Number.isFinite(v) ? `${v.toFixed(2)}%` : '—')

export default function CampaignChartTooltip({ active, payload }) {
  if (active && payload && payload.length) {
    const byKey = (key) => payload.find((p) => p.dataKey === key)?.value
    const eventsVal = payload[0]?.payload?.events

    return (
      <div className="bg-surface-container border border-outline-variant rounded-lg p-3 shadow-lg">
        <p className="text-xs text-on-surface-variant mb-1">{payload[0]?.payload?.time ?? '—'}</p>
        <p className="text-sm text-primary">Observed CTR: {fmtPct(byKey('ctr'))}</p>
        <p className="text-sm text-tertiary">Predicted CTR: {fmtPct(byKey('predictedCtr'))}</p>
        <p className="text-sm text-error">Fraud Rate: {fmtPct(byKey('fraudRate'))}</p>
        <p className="text-xs text-on-surface-variant mt-1">
          Events: {eventsVal !== undefined && eventsVal !== null ? eventsVal.toLocaleString() : '—'}
        </p>
      </div>
    )
  }
  return null
}
