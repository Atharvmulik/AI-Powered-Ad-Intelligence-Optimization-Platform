// src/components/analytics/ComparisonPanel.jsx
// Full-width card shown after "Compare" — real KPIs for two periods side by side.

const formatValue = (value, unit) => {
  if (value === null || value === undefined) return '—'
  if (unit === '%') return `${Number(value).toFixed(2)}%`
  if (unit === 'ms') return `${Number(value).toFixed(1)} ms`
  if (unit === 'score') return Number(value).toFixed(3)
  return Math.round(Number(value)).toLocaleString()
}

function changeTone(metric) {
  if (metric.change === null || metric.change === 0 || metric.higher_is_better === null) return 'text-on-surface-variant'
  const improved = metric.higher_is_better ? metric.change > 0 : metric.change < 0
  return improved ? 'text-emerald-300' : 'text-red-300'
}

function formatChange(metric) {
  if (metric.change === null) return '—'
  const sign = metric.change > 0 ? '+' : metric.change < 0 ? '−' : ''
  const amount = formatValue(Math.abs(metric.change), metric.unit)
  const percent = metric.change_pct === null ? '' : ` (${metric.change_pct > 0 ? '+' : metric.change_pct < 0 ? '−' : ''}${Math.abs(metric.change_pct).toFixed(1)}%)`
  return `${sign}${amount}${percent}`
}

export default function ComparisonPanel({ comparison, onClear }) {
  if (!comparison) return null

  return (
    <div className="bg-surface-container-low border border-outline-variant rounded-xl p-6">
      <div className="flex items-start justify-between gap-4 mb-4">
        <div className="flex items-center gap-2">
          <span className="material-symbols-outlined text-primary">compare_arrows</span>
          <div>
            <h3 className="text-on-surface font-bold text-title-lg">Period Comparison</h3>
            <p className="text-xs text-on-surface-variant">
              A: {comparison.labelA} ({comparison.displayA}) &nbsp;vs&nbsp; B: {comparison.labelB} ({comparison.displayB})
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClear}
          className="text-xs px-3 py-1.5 rounded-lg border border-outline-variant text-on-surface-variant hover:bg-surface-container-high transition-colors"
        >
          Clear comparison
        </button>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-[10px] uppercase tracking-wider text-on-surface-variant text-left">
              <th className="py-2 pr-4 font-semibold">Metric</th>
              <th className="py-2 pr-4 font-semibold text-right">Period A</th>
              <th className="py-2 pr-4 font-semibold text-right">Period B</th>
              <th className="py-2 font-semibold text-right">Change (A − B)</th>
            </tr>
          </thead>
          <tbody>
            {comparison.metrics.map((metric) => (
              <tr key={metric.key} className="border-t border-outline-variant/30">
                <td className="py-2 pr-4 text-on-surface">{metric.label}</td>
                <td className="py-2 pr-4 text-right font-mono text-on-surface">{formatValue(metric.period_a, metric.unit)}</td>
                <td className="py-2 pr-4 text-right font-mono text-on-surface">{formatValue(metric.period_b, metric.unit)}</td>
                <td className={`py-2 text-right font-mono ${changeTone(metric)}`}>{formatChange(metric)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
