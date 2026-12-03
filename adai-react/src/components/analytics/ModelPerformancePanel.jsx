// src/components/analytics/ModelPerformancePanel.jsx
// ML row (8/12 cols) — how well the CTR model's predictions match what users actually did.

const pct = (value, digits = 1) =>
  value === null || value === undefined ? '—' : `${(Number(value) * 100).toFixed(digits)}%`

const num = (value, digits = 2) =>
  value === null || value === undefined ? '—' : Number(value).toFixed(digits)

function aucTone(auc) {
  if (auc === null || auc === undefined) return 'text-on-surface'
  if (auc >= 0.7) return 'text-emerald-300'
  if (auc >= 0.55) return 'text-amber-300'
  return 'text-red-300'
}

function verdict(auc) {
  if (auc === null || auc === undefined) return 'Not enough clicks in the window to measure how well the model ranks events.'
  if (auc < 0.5) return `AUC ${auc.toFixed(2)}: the model ranks events worse than chance, so its scores are not yet usable for targeting.`
  if (auc < 0.55) return `AUC ${auc.toFixed(2)}: barely better than chance, so the model does not yet separate clickers from non-clickers.`
  if (auc < 0.7) return `AUC ${auc.toFixed(2)}: moderate discrimination.`
  return `AUC ${auc.toFixed(2)}: the model separates clickers from non-clickers well.`
}

function Metric({ label, value, tone = 'text-on-surface', hint }) {
  return (
    <div className="p-3 rounded-lg bg-surface-container-lowest border border-outline-variant/40">
      <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">{label}</p>
      <p className={`text-xl font-bold mt-1 ${tone}`}>{value}</p>
      {hint && <p className="text-[10px] text-on-surface-variant mt-1">{hint}</p>}
    </div>
  )
}

function CalibrationChart({ buckets }) {
  const peak = Math.max(0.05, ...buckets.flatMap((b) => [b.mean_predicted, b.actual_rate]))
  return (
    <div>
      <div className="flex items-end gap-2 h-32 border-b border-outline-variant/30">
        {buckets.map((b) => (
          <div
            key={b.bin_start}
            className="flex-1 flex items-end justify-center gap-0.5 h-full"
            title={`Predicted ${pct(b.mean_predicted)} · actual ${pct(b.actual_rate)} · ${b.count} events`}
          >
            <div className="w-2.5 rounded-t bg-[#c0c1ff]" style={{ height: `${Math.max(2, (b.mean_predicted / peak) * 100)}%` }} />
            <div className="w-2.5 rounded-t bg-[#ffb783]" style={{ height: `${Math.max(2, (b.actual_rate / peak) * 100)}%` }} />
          </div>
        ))}
      </div>
      <div className="flex gap-2 mt-1">
        {buckets.map((b) => (
          <span key={b.bin_start} className="flex-1 text-center text-[9px] font-mono text-on-surface-variant">
            {b.bin_start.toFixed(1)}
          </span>
        ))}
      </div>
      <div className="flex items-center gap-4 mt-3 text-[10px] text-on-surface-variant">
        <span className="flex items-center gap-1"><span className="w-2 h-2 rounded-sm bg-[#c0c1ff]" /> Predicted click rate</span>
        <span className="flex items-center gap-1"><span className="w-2 h-2 rounded-sm bg-[#ffb783]" /> Actual click rate</span>
        <span className="ml-auto">grouped by predicted probability</span>
      </div>
    </div>
  )
}

export default function ModelPerformancePanel({ modelPerformance, loading }) {
  const data = modelPerformance
  const latency = data?.latency
  const hasData = data && data.sample_size > 0

  return (
    <div className="col-span-12 lg:col-span-8 bg-surface-container-low border border-outline-variant rounded-xl p-6 flex flex-col">
      <div className="flex items-center justify-between mb-5">
        <div className="flex items-center gap-2">
          <span className="material-symbols-outlined text-primary">model_training</span>
          <div>
            <h3 className="text-on-surface font-bold text-title-lg">CTR Model Performance</h3>
            <p className="text-xs text-on-surface-variant">
              Predicted vs actual clicks{data ? ` · last ${data.window_hours}h · ${data.sample_size.toLocaleString()} events` : ''}
            </p>
          </div>
        </div>
      </div>

      {loading && !data ? (
        <p className="text-sm text-on-surface-variant">Loading model metrics…</p>
      ) : !hasData ? (
        <p className="text-sm text-on-surface-variant">No scored events in the last 24 hours. Start the synthetic runner to generate traffic.</p>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">
            <Metric label="AUC" value={num(data.auc)} tone={aucTone(data.auc)} hint="0.5 = no better than chance" />
            <Metric
              label="Brier skill"
              value={num(data.brier_skill)}
              tone={data.brier_skill !== null && data.brier_skill > 0 ? 'text-emerald-300' : 'text-red-300'}
              hint="above 0 beats the base rate"
            />
            <Metric label="Calibration accuracy" value={data.calibration_accuracy === null ? '—' : `${data.calibration_accuracy.toFixed(1)}%`} hint={`error ${pct(data.ece)}`} />
            <Metric label="Predicted / actual" value={`${pct(data.mean_predicted)} / ${pct(data.actual_rate)}`} hint="mean click rate" />
          </div>

          {data.buckets.length > 0 && <CalibrationChart buckets={data.buckets} />}

          <p className="text-sm text-on-surface mt-5">{verdict(data.auc)}</p>

          {latency && latency.sample_size > 0 && (
            <div className="mt-4 pt-4 border-t border-outline-variant/30 flex flex-wrap gap-x-8 gap-y-2 text-xs text-on-surface-variant">
              <span>Inference latency p50 <b className="text-on-surface">{num(latency.p50_ms, 1)} ms</b></span>
              <span>p95 <b className="text-on-surface">{num(latency.p95_ms, 1)} ms</b></span>
              <span>mean <b className="text-on-surface">{num(latency.mean_ms, 1)} ms</b></span>
              <span>
                over {latency.target_ms} ms target{' '}
                <b className={latency.over_target_share > 0.1 ? 'text-amber-300' : 'text-emerald-300'}>{pct(latency.over_target_share)}</b>
              </span>
            </div>
          )}
        </>
      )}
    </div>
  )
}
