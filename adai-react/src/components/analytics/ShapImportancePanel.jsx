// src/components/analytics/ShapImportancePanel.jsx
// ML row (6/12 cols) — global feature importance from real prediction-level SHAP rows.

export default function ShapImportancePanel({ shapImportance, loading }) {
  const data = shapImportance
  const hasData = data && data.features.length > 0
  const maxImportance = hasData ? Math.max(...data.features.map((f) => f.importance_pct), 1) : 1

  return (
    <div className="col-span-12 lg:col-span-6 bg-surface-container-low border border-outline-variant rounded-xl p-6 flex flex-col">
      <div className="flex items-center gap-2 mb-5">
        <span className="material-symbols-outlined text-primary">insights</span>
        <div>
          <h3 className="text-on-surface font-bold text-title-lg">What Drives Click Predictions</h3>
          <p className="text-xs text-on-surface-variant">
            {data
              ? `SHAP importance · last ${data.window_hours}h · ${data.explained_predictions.toLocaleString()} explained predictions`
              : 'SHAP importance · last 24h'}
          </p>
        </div>
      </div>

      {loading && !data ? (
        <p className="text-sm text-on-surface-variant">Loading explanations…</p>
      ) : !hasData ? (
        <p className="text-sm text-on-surface-variant">No SHAP explanations in the last 24 hours.</p>
      ) : (
        <>
          <div className="space-y-3">
            {data.features.map((feature) => (
              <div key={feature.feature}>
                <div className="flex justify-between text-sm">
                  <span className="text-on-surface capitalize">{feature.feature}</span>
                  <span className="font-mono text-on-surface-variant">
                    {feature.importance_pct.toFixed(1)}%
                    <span className={feature.mean_shap >= 0 ? ' text-emerald-300' : ' text-red-300'}>
                      {feature.mean_shap >= 0 ? ' ▲ raises' : ' ▼ lowers'}
                    </span>
                  </span>
                </div>
                <div className="h-1.5 mt-1 rounded bg-surface-container-highest">
                  <div
                    className={`h-full rounded ${feature.mean_shap >= 0 ? 'bg-emerald-400/80' : 'bg-red-400/80'}`}
                    style={{ width: `${(feature.importance_pct / maxImportance) * 100}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
          <p className="text-[10px] text-on-surface-variant mt-4">
            Share of total absolute SHAP contribution across each prediction's top features. Arrows show the average direction.
          </p>
        </>
      )}
    </div>
  )
}
