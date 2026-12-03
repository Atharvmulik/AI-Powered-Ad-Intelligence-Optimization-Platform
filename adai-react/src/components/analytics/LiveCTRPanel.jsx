// src/components/analytics/LiveCTRPanel.jsx
// Bento row 1 (left 8/12 cols) — Live CTR trend: chart, legend that says what each line is,
// and a plain-English reading of what the numbers mean.

import LiveCTRChart from './LiveCTRChart';
import { MIN_EVENTS_PER_POINT, describeCtr, isReliable } from '@/utils/ctrChartHelpers';

const TONE_STYLES = {
  good: { icon: 'check_circle', color: 'text-emerald-300' },
  warn: { icon: 'warning', color: 'text-amber-300' },
  info: { icon: 'info', color: 'text-on-surface-variant' },
};

const pct = (value) => (typeof value === 'number' ? `${value.toFixed(1)}%` : null);

function LegendItem({ swatch, label, hint }) {
  return (
    <div className="flex items-start gap-2 text-xs" title={hint}>
      <span className="mt-1.5 shrink-0">{swatch}</span>
      <span>
        <span className="text-on-surface font-medium">{label}</span>
        <span className="text-on-surface-variant"> — {hint}</span>
      </span>
    </div>
  );
}

const line = (color, dash) => (
  <svg width="22" height="6">
    <line x1="0" y1="3" x2="22" y2="3" stroke={color} strokeWidth="2" strokeDasharray={dash} />
  </svg>
);

export default function LiveCTRPanel({ ctrTrend, loading }) {
  const points = ctrTrend?.points ?? [];
  const target = ctrTrend?.target_ctr;
  const current = ctrTrend?.current_ctr;
  const raw = ctrTrend?.current_raw_ctr ?? null;
  const predicted = ctrTrend?.current_predicted_ctr ?? null;

  const readings = describeCtr({ current, raw, predicted, target, points });
  const hasSparse = points.some((point) => !isReliable(point));

  return (
    <div className="col-span-12 lg:col-span-8 bg-surface-container-low border border-outline-variant rounded-xl p-6 relative overflow-hidden">
      <div className="flex items-start justify-between mb-4 gap-4">
        <div>
          <div className="flex items-center gap-2">
            <h3 className="text-on-surface font-bold text-title-lg">Live CTR Trend</h3>
            <span className="text-[10px] font-bold px-2 py-0.5 bg-primary/15 border border-primary/30 text-primary rounded-full">LIVE</span>
          </div>
          <p className="text-xs text-on-surface-variant mt-0.5 max-w-md">
            Of every 100 ads shown, how many were clicked. One point per minute over the last 20 minutes.
          </p>
        </div>
        <div className="text-right shrink-0">
          <p className="text-3xl font-black text-primary leading-none">{loading || typeof current !== 'number' ? '--' : `${current.toFixed(2)}%`}</p>
          <p className="text-xs text-on-surface-variant mt-1">fraud-filtered CTR</p>
          {(pct(raw) || pct(predicted)) && (
            <p className="text-[10px] text-on-surface-variant mt-1">
              {pct(raw) && <>raw {pct(raw)}</>}
              {pct(raw) && pct(predicted) && ' · '}
              {pct(predicted) && <>model predicted {pct(predicted)}</>}
            </p>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-1.5 mb-3">
        <LegendItem swatch={line('#a78bfa')} label="Fraud-filtered CTR" hint="real clicks ÷ impressions, fraud-flagged clicks removed" />
        <LegendItem swatch={line('#7dd3fc', '6 3')} label="Raw CTR" hint="the same, before removing fraud" />
        <LegendItem swatch={line('#fbbf24', '2 3')} label="Predicted CTR" hint="what the click model expected" />
        <LegendItem swatch={line('#94a3b8', '8 4')} label={typeof target === 'number' ? `Target ${target.toFixed(1)}%` : 'Target'} hint="goal to stay above" />
      </div>

      <div className="h-64">
        {loading && <div className="h-full flex items-center justify-center text-xs text-on-surface-variant">Loading...</div>}
        {!loading && points.length > 1 && <LiveCTRChart points={points} target={target} />}
        {!loading && points.length <= 1 && (
          <div className="h-full flex items-center justify-center text-xs text-on-surface-variant">
            Waiting for CTR data… start the synthetic runner to generate traffic.
          </div>
        )}
      </div>

      {hasSparse && (
        <p className="text-[10px] text-on-surface-variant mt-1">
          Hollow dots are minutes with fewer than {MIN_EVENTS_PER_POINT} events: too few to trust, so the line skips them.
        </p>
      )}

      {readings.length > 0 && (
        <div className="mt-4 pt-4 border-t border-outline-variant/30">
          <p className="text-[10px] uppercase tracking-wider text-on-surface-variant mb-2">What this means</p>
          <ul className="space-y-1.5">
            {readings.map((reading) => (
              <li key={reading.text} className="flex items-start gap-2 text-sm text-on-surface">
                <span className={`material-symbols-outlined text-[16px] mt-0.5 ${TONE_STYLES[reading.tone].color}`}>{TONE_STYLES[reading.tone].icon}</span>
                {reading.text}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
