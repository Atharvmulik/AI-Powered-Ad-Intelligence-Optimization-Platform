// src/components/analytics/FraudBreakdownPanel.jsx
// ML row (4/12 cols) — fraud score distribution and the categories of flagged events.

export default function FraudBreakdownPanel({ fraudBreakdown, loading }) {
  const data = fraudBreakdown
  const hasData = data && data.scored > 0
  // Square-root scale so the few high-score events stay visible next to the many clean ones.
  const peak = hasData ? Math.max(...data.histogram.map((b) => Math.sqrt(b.count)), 1) : 1

  return (
    <div className="col-span-12 lg:col-span-4 bg-surface-container-low border border-outline-variant rounded-xl p-6 flex flex-col">
      <div className="flex items-center gap-2 mb-5">
        <span className="material-symbols-outlined text-primary">shield</span>
        <div>
          <h3 className="text-on-surface font-bold text-title-lg">Fraud Score Breakdown</h3>
          <p className="text-xs text-on-surface-variant">{data ? `Last ${data.window_hours}h` : 'Last 24h'}</p>
        </div>
      </div>

      {loading && !data ? (
        <p className="text-sm text-on-surface-variant">Loading fraud scores…</p>
      ) : !hasData ? (
        <p className="text-sm text-on-surface-variant">No scored events in the last 24 hours.</p>
      ) : (
        <>
          <div className="flex items-end justify-between mb-4">
            <div>
              <p className="text-3xl font-black text-on-surface">{data.flagged_rate.toFixed(1)}%</p>
              <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">
                flagged · {data.flagged.toLocaleString()} of {data.scored.toLocaleString()}
              </p>
            </div>
            <p className="text-xs text-on-surface-variant text-right">
              threshold {data.threshold.toFixed(2)}
              <br />
              mean score {data.avg_fraud_probability === null ? '—' : data.avg_fraud_probability.toFixed(3)}
            </p>
          </div>

          <div className="flex items-end gap-1 h-24 border-b border-outline-variant/30">
            {data.histogram.map((bucket) => (
              <div
                key={bucket.bin_start}
                className="flex-1 flex items-end h-full"
                title={`${bucket.bin_start.toFixed(1)}–${bucket.bin_end.toFixed(1)}: ${bucket.count} events`}
              >
                <div
                  className={`w-full rounded-t ${bucket.bin_start >= data.threshold ? 'bg-red-400/80' : 'bg-[#c0c1ff]/70'}`}
                  style={{ height: `${Math.max(bucket.count > 0 ? 4 : 0, (Math.sqrt(bucket.count) / peak) * 100)}%` }}
                />
              </div>
            ))}
          </div>
          <div className="flex justify-between text-[9px] font-mono text-on-surface-variant mt-1">
            <span>0.0</span>
            <span>fraud score</span>
            <span>1.0</span>
          </div>

          <div className="mt-5 space-y-2">
            <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">Flagged event categories</p>
            {data.categories.length === 0 ? (
              <p className="text-sm text-on-surface-variant">No flagged events.</p>
            ) : (
              data.categories.map((category) => (
                <div key={category.category} className="flex items-center justify-between text-sm">
                  <span className="text-on-surface">{category.category}</span>
                  <span className="font-mono text-on-surface-variant">
                    {category.count.toLocaleString()} · avg {category.avg_score.toFixed(2)}
                  </span>
                </div>
              ))
            )}
          </div>
        </>
      )}
    </div>
  )
}
