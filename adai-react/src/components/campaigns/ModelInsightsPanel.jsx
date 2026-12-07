// src/components/campaigns/ModelInsightsPanel.jsx
// Live health of the CTR, fraud and recommendation models (from ml_prediction_logs).

const LATENCY_TARGET_MS = 100

const pct = (v, digits = 1) => (Number.isFinite(v) ? `${(v * 100).toFixed(digits)}%` : '—')
const num = (v, digits = 2) => (Number.isFinite(v) ? v.toFixed(digits) : '—')

function StatCard({ title, icon, accent, border, children }) {
  return (
    <div className={`p-4 bg-surface-container-low border border-outline-variant rounded-xl border-l-4 ${border}`}>
      <div className="flex justify-between items-start mb-3">
        <p className="text-xs font-label-md text-on-surface-variant uppercase tracking-wider">{title}</p>
        <span className={`material-symbols-outlined text-base ${accent}`}>{icon}</span>
      </div>
      {children}
    </div>
  )
}

function Row({ label, value, valueClass = 'text-on-surface' }) {
  return (
    <div className="flex justify-between text-xs mt-1">
      <span className="text-on-surface-variant">{label}</span>
      <span className={`font-mono ${valueClass}`}>{value}</span>
    </div>
  )
}

export default function ModelInsightsPanel({ modelInsights, campaigns }) {
  const header = (
    <div className="mb-6">
      <h2 className="font-headline-lg text-headline-lg text-on-surface">Model Intelligence</h2>
      <p className="font-body-md text-on-surface-variant">
        Live health of the CTR, fraud and recommendation models
        {modelInsights ? ` · last ${modelInsights.window_minutes} minutes` : ''}
      </p>
    </div>
  )

  if (!modelInsights) {
    return (
      <section>
        {header}
        <p className="text-on-surface-variant font-body-md">Model insights are not available right now.</p>
      </section>
    )
  }

  if (modelInsights.ctr_model.status === 'no_data') {
    return (
      <section>
        {header}
        <p className="text-on-surface-variant font-body-md">
          No predictions in this window. Start the synthetic runner to generate scored events.
        </p>
      </section>
    )
  }

  const { ctr_model: ctr, fraud_model: fraud, recommendation_engine: rec, latency } = modelInsights

  // Observed CTR across all campaigns (all-time) vs the model's recent mean prediction
  const totalImpressions = (campaigns ?? []).reduce((s, c) => s + (c.impressions ?? 0), 0)
  const totalClicks = (campaigns ?? []).reduce((s, c) => s + (c.raw_clicks ?? 0), 0)
  const observedCtr = totalImpressions > 0 ? totalClicks / totalImpressions : null
  const gap = observedCtr !== null && Number.isFinite(ctr.average_prediction)
    ? ctr.average_prediction - observedCtr
    : null

  const p95 = latency.p95_ms
  const aboveTarget = Number.isFinite(p95) && p95 > LATENCY_TARGET_MS
  const highRiskShare = fraud.prediction_count > 0 ? fraud.high_risk_count / fraud.prediction_count : null

  const rows = [...(modelInsights.campaigns ?? [])]
    .sort((a, b) => (b.high_risk_count - a.high_risk_count) || ((b.avg_fraud_probability ?? 0) - (a.avg_fraud_probability ?? 0)))
    .slice(0, 8)

  return (
    <section>
      {header}

      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-gutter mb-6">
        <StatCard title="CTR Model" icon="ads_click" accent="text-primary" border="border-primary">
          <p className="text-2xl font-bold text-primary">{pct(ctr.average_prediction)}</p>
          <p className="text-[10px] text-on-surface-variant">mean predicted CTR · {ctr.prediction_count.toLocaleString()} predictions</p>
          <Row label="Range" value={`${pct(ctr.min_prediction)} – ${pct(ctr.max_prediction)}`} />
          <Row label="Observed CTR (all-time)" value={pct(observedCtr)} />
          {gap !== null && (
            <Row
              label="Prediction gap"
              value={`${gap >= 0 ? '+' : ''}${(gap * 100).toFixed(1)} pts`}
              valueClass={Math.abs(gap) > 0.05 ? 'text-amber-500' : 'text-green-500'}
            />
          )}
        </StatCard>

        <StatCard title="Fraud Model" icon="shield" accent="text-error" border="border-error">
          <p className="text-2xl font-bold text-error">{pct(fraud.average_risk)}</p>
          <p className="text-[10px] text-on-surface-variant">mean fraud risk score</p>
          <Row label="High risk (>= 0.5)" value={`${fraud.high_risk_count.toLocaleString()}${highRiskShare !== null ? ` (${(highRiskShare * 100).toFixed(1)}%)` : ''}`} />
          <Row label="Critical (>= 0.9)" value={fraud.critical_count.toLocaleString()} />
          <Row label="Max score" value={num(fraud.max_risk)} />
        </StatCard>

        <StatCard title="Recommendation Engine" icon="recommend" accent="text-info" border="border-info">
          <p className="text-2xl font-bold text-info">{num(rec.average_score)}</p>
          <p className="text-[10px] text-on-surface-variant">mean recommendation score</p>
          <Row label="Recommendations" value={rec.recommendation_count.toLocaleString()} />
          <Row label="Distinct ads" value={rec.unique_ads.toLocaleString()} />
        </StatCard>

        <StatCard title="Inference Latency" icon="speed" accent="text-tertiary" border="border-tertiary">
          <p className={`text-2xl font-bold ${aboveTarget ? 'text-amber-500' : 'text-tertiary'}`}>
            {Number.isFinite(p95) ? `${Math.round(p95)}ms` : '—'}
          </p>
          <p className="text-[10px] text-on-surface-variant">p95 · target &lt; {LATENCY_TARGET_MS}ms</p>
          <Row label="Mean" value={Number.isFinite(latency.average_ms) ? `${Math.round(latency.average_ms)}ms` : '—'} />
          <Row
            label="Status"
            value={!Number.isFinite(p95) ? '—' : aboveTarget ? 'Above target' : 'Within target'}
            valueClass={aboveTarget ? 'text-amber-500' : 'text-green-500'}
          />
        </StatCard>
      </div>

      <div className="bg-surface-container-low border border-outline-variant rounded-xl overflow-hidden">
        <div className="p-4 border-b border-outline-variant">
          <h3 className="font-title-lg text-title-lg">Campaigns with the most high-risk predictions</h3>
        </div>
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-outline-variant text-xs font-label-md text-on-surface-variant uppercase tracking-wider">
              <th className="p-3">Campaign</th>
              <th className="p-3 text-right">Predictions</th>
              <th className="p-3 text-right">Avg CTR prob.</th>
              <th className="p-3 text-right">Avg fraud risk</th>
              <th className="p-3 text-right">High risk</th>
              <th className="p-3 text-right">Avg latency</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-outline-variant">
            {rows.map((r) => (
              <tr key={r.campaign_id} className="hover:bg-surface-container transition-colors text-sm">
                <td className="p-3 text-on-surface">{r.campaign_name}</td>
                <td className="p-3 text-right font-mono text-on-surface-variant">{r.prediction_count.toLocaleString()}</td>
                <td className="p-3 text-right font-mono text-primary">{pct(r.avg_click_probability)}</td>
                <td className="p-3 text-right font-mono text-error">{pct(r.avg_fraud_probability)}</td>
                <td className="p-3 text-right font-mono text-on-surface">{r.high_risk_count}</td>
                <td className="p-3 text-right font-mono text-on-surface-variant">
                  {Number.isFinite(r.avg_latency_ms) ? `${Math.round(r.avg_latency_ms)}ms` : '—'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}
