// src/components/analytics/LiveCTRChart.jsx
// SVG line chart of per-minute CTR: fraud-filtered (solid), raw (dashed) and model-predicted
// (dotted) against a target line, with titled axes and a hover read-out.
// Props: points — [{ timestamp, ctr, raw_ctr, predicted_ctr, events }], target — number (%)

import { useState } from 'react';
import { MIN_EVENTS_PER_POINT, buildRuns, formatTimeLabel, isReliable, niceScale } from '@/utils/ctrChartHelpers';

const W = 640;
const H = 270;
const PAD = { top: 16, right: 76, bottom: 58, left: 60 };
const CHART_W = W - PAD.left - PAD.right;
const CHART_H = H - PAD.top - PAD.bottom;

const SERIES = [
  { key: 'ctr', label: 'Fraud-filtered', color: '#a78bfa', width: 2.5, dash: undefined },
  { key: 'raw_ctr', label: 'Raw', color: '#7dd3fc', width: 1.5, dash: '6 3' },
  { key: 'predicted_ctr', label: 'Predicted', color: '#fbbf24', width: 1.5, dash: '2 3' },
];

const pct = (value) => (typeof value === 'number' ? `${value.toFixed(1)}%` : '—');

export default function LiveCTRChart({ points, target }) {
  const [hover, setHover] = useState(null);
  const count = points.length;

  const plotted = points
    .filter(isReliable)
    .flatMap((p) => [p.ctr, p.raw_ctr, p.predicted_ctr])
    .filter((v) => typeof v === 'number');
  const dataMax = Math.max(...plotted, typeof target === 'number' ? target : 0, 1);
  const scale = niceScale(dataMax * 1.08);

  const toX = (i) => PAD.left + (i / Math.max(count - 1, 1)) * CHART_W;
  const toY = (v) => PAD.top + CHART_H - (v / scale.max) * CHART_H;

  const labelEvery = Math.max(1, Math.ceil(count / 6));
  const xLabels = points.map((_, i) => i).filter((i) => i % labelEvery === 0 || i === count - 1);
  const lastReliable = [...points].map((p, i) => ({ p, i })).reverse().find(({ p }) => isReliable(p) && typeof p.ctr === 'number');
  const hovered = hover === null ? null : points[hover];

  const handleMove = (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    const x = ((event.clientX - box.left) / box.width) * W;
    const index = Math.round(((x - PAD.left) / CHART_W) * (count - 1));
    setHover(Math.min(count - 1, Math.max(0, index)));
  };

  const tooltipX = hover === null ? 0 : Math.min(Math.max(toX(hover) + 10, PAD.left), W - PAD.right - 150);

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full h-full"
      preserveAspectRatio="xMidYMid meet"
      role="img"
      aria-label={`Line chart of click-through rate per minute. Latest fraud-filtered CTR ${pct(lastReliable?.p.ctr)}, target ${pct(target)}.`}
    >
      {/* Y grid + tick labels */}
      {scale.ticks.map((tick) => (
        <g key={tick}>
          <line x1={PAD.left} y1={toY(tick)} x2={W - PAD.right} y2={toY(tick)} stroke="#2a2a3a" strokeWidth="1" strokeDasharray={tick === 0 ? undefined : '4 4'} />
          <text x={PAD.left - 8} y={toY(tick) + 3} textAnchor="end" fontSize="10" fill="#8a8aa5">
            {tick}%
          </text>
        </g>
      ))}
      <text transform={`translate(14 ${PAD.top + CHART_H / 2}) rotate(-90)`} textAnchor="middle" fontSize="10.5" fill="#a0a0bd">
        CTR (%) — clicks ÷ impressions
      </text>

      {/* Target line */}
      {typeof target === 'number' && (
        <>
          <line x1={PAD.left} y1={toY(target)} x2={W - PAD.right} y2={toY(target)} stroke="#94a3b8" strokeWidth="1.5" strokeDasharray="8 4" />
          <text x={W - PAD.right + 6} y={toY(target) + 3} fontSize="10" fill="#94a3b8">
            Target {target.toFixed(1)}%
          </text>
        </>
      )}

      {/* Area under the fraud-filtered line */}
      <defs>
        <linearGradient id="ctrArea" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#a78bfa" stopOpacity="0.28" />
          <stop offset="100%" stopColor="#a78bfa" stopOpacity="0.02" />
        </linearGradient>
      </defs>
      {buildRuns(points, 'ctr')
        .filter((run) => run.length > 1)
        .map((run) => (
          <polygon
            key={`area-${run[0].index}`}
            points={`${run.map((r) => `${toX(r.index)},${toY(r.value)}`).join(' ')} ${toX(run.at(-1).index)},${toY(0)} ${toX(run[0].index)},${toY(0)}`}
            fill="url(#ctrArea)"
          />
        ))}

      {/* Series lines (raw and predicted first so the main line sits on top) */}
      {[...SERIES].reverse().map((series) =>
        buildRuns(points, series.key).map((run) =>
          run.length > 1 ? (
            <polyline
              key={`${series.key}-${run[0].index}`}
              points={run.map((r) => `${toX(r.index)},${toY(r.value)}`).join(' ')}
              fill="none"
              stroke={series.color}
              strokeWidth={series.width}
              strokeDasharray={series.dash}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
          ) : (
            <circle key={`${series.key}-${run[0].index}`} cx={toX(run[0].index)} cy={toY(run[0].value)} r="2.5" fill={series.color} />
          ),
        ),
      )}

      {/* Low-volume minutes: hollow dots on the main series */}
      {points.map((p, i) =>
        !isReliable(p) && typeof p.ctr === 'number' ? (
          <circle key={`sparse-${i}`} cx={toX(i)} cy={toY(p.ctr)} r="3.5" fill="none" stroke="#a78bfa" strokeWidth="1.2" strokeDasharray="2 2" />
        ) : null,
      )}

      {/* Latest reliable value */}
      {lastReliable && (
        <circle cx={toX(lastReliable.i)} cy={toY(lastReliable.p.ctr)} r="5" fill="#a78bfa" stroke="#e0e0ff" strokeWidth="2" />
      )}

      {/* X axis */}
      <line x1={PAD.left} y1={PAD.top + CHART_H} x2={W - PAD.right} y2={PAD.top + CHART_H} stroke="#3a3a4f" strokeWidth="1" />
      {xLabels.map((i) => (
        <text key={i} x={toX(i)} y={PAD.top + CHART_H + 16} textAnchor="middle" fontSize="10" fill="#8a8aa5">
          {formatTimeLabel(points[i].timestamp)}
        </text>
      ))}
      <text x={PAD.left + CHART_W / 2} y={H - 8} textAnchor="middle" fontSize="10.5" fill="#a0a0bd">
        Time (UTC) — one point = one minute of traffic
      </text>

      {/* Hover read-out */}
      {hovered && (
        <g pointerEvents="none">
          <line x1={toX(hover)} y1={PAD.top} x2={toX(hover)} y2={PAD.top + CHART_H} stroke="#6b6b8a" strokeWidth="1" strokeDasharray="3 3" />
          {SERIES.map((series) =>
            typeof hovered[series.key] === 'number' ? (
              <circle key={series.key} cx={toX(hover)} cy={toY(hovered[series.key])} r="3.5" fill={series.color} />
            ) : null,
          )}
          <rect x={tooltipX} y={PAD.top + 4} width="150" height={isReliable(hovered) ? 78 : 92} rx="6" fill="#14141f" stroke="#3a3a4f" />
          <text x={tooltipX + 10} y={PAD.top + 20} fontSize="10.5" fontWeight="700" fill="#e0e0ff">
            {formatTimeLabel(hovered.timestamp)} UTC
          </text>
          {SERIES.map((series, row) => (
            <text key={series.key} x={tooltipX + 10} y={PAD.top + 36 + row * 14} fontSize="10" fill={series.color}>
              {series.label}: {pct(hovered[series.key])}
            </text>
          ))}
          <text x={tooltipX + 10} y={PAD.top + 36 + SERIES.length * 14} fontSize="10" fill="#a0a0bd">
            Events: {hovered.events ?? '—'}
          </text>
          {!isReliable(hovered) && (
            <text x={tooltipX + 10} y={PAD.top + 36 + SERIES.length * 14 + 14} fontSize="9" fill="#fbbf24">
              under {MIN_EVENTS_PER_POINT} events: unreliable
            </text>
          )}
        </g>
      )}
      <rect x={PAD.left} y={PAD.top} width={CHART_W} height={CHART_H} fill="transparent" onMouseMove={handleMove} onMouseLeave={() => setHover(null)} />
    </svg>
  );
}
