// src/components/analytics/AiGrowthPrediction.jsx
// Row 3 (6/12 cols) — "Is the AI working, and what should I do about it?"
// Props: aiGrowthPrediction, modelPerformance, fraudBreakdown, shapImportance, loading, error

import AiOutlookChart from './AiOutlookChart';
import { CONFIDENCE_TONE, aucVerdict, calibrationVerdict, forecastSentence, fraudVerdict, recommendActions } from '@/utils/aiGrowthHelpers';

const TONE_TEXT = {
  good: 'text-emerald-300',
  warn: 'text-amber-300',
  bad: 'text-red-300',
  info: 'text-violet-300',
  neutral: 'text-on-surface-variant',
};
const TONE_BADGE = {
  good: 'border-emerald-400/30 bg-emerald-500/10 text-emerald-300',
  warn: 'border-amber-400/30 bg-amber-500/10 text-amber-300',
  bad: 'border-red-400/30 bg-red-500/10 text-red-300',
  info: 'border-violet-400/30 bg-violet-500/10 text-violet-300',
  neutral: 'border-outline-variant text-on-surface-variant',
};

const pct = (fraction) => (typeof fraction === 'number' ? `${(fraction * 100).toFixed(1)}%` : '—');

function Tile({ label, value, verdict, hint }) {
  return (
    <div className="p-3 rounded-lg bg-surface-container-lowest border border-outline-variant/40">
      <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">{label}</p>
      <p className="text-xl font-bold text-on-surface mt-1">{value}</p>
      <p className={`text-xs font-semibold mt-0.5 ${TONE_TEXT[verdict.tone]}`}>{verdict.label}</p>
      <p className="text-[10px] text-on-surface-variant mt-1">{hint}</p>
    </div>
  );
}

export default function AiGrowthPrediction({ aiGrowthPrediction, modelPerformance, fraudBreakdown, shapImportance, loading, error }) {
  const growth = aiGrowthPrediction;
  const auc = modelPerformance?.auc ?? null;
  const predicted = modelPerformance?.mean_predicted ?? null;
  const actual = modelPerformance?.actual_rate ?? null;
  const flaggedRate = fraudBreakdown?.flagged_rate ?? null;
  const confidence = growth?.forecast_confidence ?? 'Low';
  const trusted = confidence === 'Medium' || confidence === 'High';
  const topDrivers = (shapImportance?.features ?? []).slice(0, 3);

  const aucInfo = aucVerdict(auc);
  const calibrationInfo = calibrationVerdict(predicted, actual);
  const actions = recommendActions({ auc, predicted, actual, flaggedRate, confidence, growth: growth?.growth_forecast });

  return (
    <div className="col-span-12 md:col-span-6 lg:col-span-6 bg-surface-container-low border border-outline-variant rounded-xl p-6">
      <div className="flex items-start justify-between gap-3 mb-1">
        <div className="flex items-center gap-2">
          <span className="material-symbols-outlined text-primary">psychology</span>
          <h3 className="text-on-surface font-bold text-title-lg">AI Growth Prediction</h3>
        </div>
        {growth?.model_version && (
          <span className="text-[10px] font-mono px-2 py-0.5 rounded border border-outline-variant text-on-surface-variant">{growth.model_version}</span>
        )}
      </div>
      <p className="text-xs text-on-surface-variant mb-5">How the AI is performing and where CTR is heading.</p>

      {loading && !growth ? (
        <p className="text-sm text-on-surface-variant">Loading AI metrics…</p>
      ) : error && !growth ? (
        <p className="text-sm text-red-300">Could not load AI metrics.</p>
      ) : (
        <>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-5">
            <Tile label="Ranking quality" value={typeof auc === 'number' ? `AUC ${auc.toFixed(2)}` : '—'} verdict={aucInfo} hint="0.5 = no better than chance" />
            <Tile label="Predicted vs actual" value={<>{pct(predicted)} <span className="text-sm font-medium text-on-surface-variant whitespace-nowrap">vs {pct(actual)}</span></>} verdict={calibrationInfo} hint="click rate, last 24h" />
            <Tile
              label="Fraud-flagged"
              value={typeof flaggedRate === 'number' ? `${flaggedRate.toFixed(1)}%` : '—'}
              verdict={fraudVerdict(flaggedRate)}
              hint="of scored traffic, last 24h"
            />
          </div>

          <div className="mb-5">
            <div className="flex items-center justify-between mb-1">
              <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">Tomorrow's CTR · last 7 days, fraud-filtered</p>
              <span className={`text-[10px] font-bold px-2 py-0.5 rounded border ${TONE_BADGE[CONFIDENCE_TONE[confidence]]}`}>Confidence: {confidence}</span>
            </div>
            <AiOutlookChart days={growth?.daily_ctr ?? []} projected={growth?.projected_ctr ?? null} showProjection={trusted} />
            <p className="text-sm text-on-surface mt-1">
              {forecastSentence({ confidence, projected: growth?.projected_ctr, growth: growth?.growth_forecast, rSquared: growth?.confidence, days: (growth?.daily_ctr ?? []).length })}
            </p>
          </div>

          {topDrivers.length > 0 && (
            <div className="mb-5">
              <p className="text-[10px] uppercase tracking-wider text-on-surface-variant mb-2">What the AI relies on most</p>
              <div className="flex flex-wrap gap-2">
                {topDrivers.map((driver) => (
                  <span key={driver.feature} className="text-xs px-2.5 py-1 rounded-full border border-outline-variant text-on-surface capitalize">
                    {driver.feature}
                    <span className={driver.mean_shap >= 0 ? ' text-emerald-300' : ' text-red-300'}>{driver.mean_shap >= 0 ? ' ▲' : ' ▼'}</span>
                    <span className="text-on-surface-variant"> {driver.importance_pct.toFixed(0)}%</span>
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="p-4 rounded-lg bg-surface-container-lowest border border-outline-variant/40">
            <p className="text-[10px] uppercase tracking-wider text-primary mb-1.5">What to do</p>
            <ul className="space-y-1.5">
              {actions.map((action) => (
                <li key={action} className="text-sm text-on-surface">{action}</li>
              ))}
            </ul>
          </div>
        </>
      )}
    </div>
  );
}