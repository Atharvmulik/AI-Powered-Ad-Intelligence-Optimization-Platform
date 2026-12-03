// src/components/analytics/AiOutlookChart.jsx
// Tiny bar chart of the last days' fraud-filtered CTR, with tomorrow's projection as a dashed bar.
// Props: days — [{ day: 'YYYY-MM-DD', ctr }], projected — number | null, showProjection — boolean

const W = 300;
const H = 104;
const PAD = { top: 16, bottom: 20, side: 6 };

export default function AiOutlookChart({ days, projected, showProjection }) {
  if (!days.length) {
    return <p className="text-xs text-on-surface-variant">No daily CTR data in the last 7 days yet.</p>;
  }
  const bars = [...days.map((d) => ({ label: d.day.slice(5), value: d.ctr, projected: false }))];
  if (showProjection && typeof projected === 'number') bars.push({ label: 'next', value: projected, projected: true });

  const peak = Math.max(...bars.map((b) => b.value), 1);
  const slot = (W - PAD.side * 2) / bars.length;
  const barWidth = Math.min(28, slot * 0.6);
  const chartHeight = H - PAD.top - PAD.bottom;

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full h-24"
      role="img"
      aria-label={`Daily CTR for the last ${days.length} days${showProjection ? ' and tomorrow\'s projection' : ''}`}
    >
      <line x1={PAD.side} y1={H - PAD.bottom} x2={W - PAD.side} y2={H - PAD.bottom} stroke="#3a3a4f" strokeWidth="1" />
      {bars.map((bar, i) => {
        const height = Math.max(2, (bar.value / peak) * chartHeight);
        const x = PAD.side + i * slot + (slot - barWidth) / 2;
        const y = H - PAD.bottom - height;
        return (
          <g key={`${bar.label}-${i}`}>
            <rect
              x={x}
              y={y}
              width={barWidth}
              height={height}
              rx="2"
              fill={bar.projected ? 'none' : '#a78bfa'}
              fillOpacity={bar.projected ? 0 : 0.85}
              stroke={bar.projected ? '#fbbf24' : 'none'}
              strokeWidth="1.5"
              strokeDasharray={bar.projected ? '4 3' : undefined}
            />
            <text x={x + barWidth / 2} y={y - 4} textAnchor="middle" fontSize="9" fill={bar.projected ? '#fbbf24' : '#c0c0dd'}>
              {bar.value.toFixed(1)}
            </text>
            <text x={x + barWidth / 2} y={H - 6} textAnchor="middle" fontSize="8.5" fill="#8a8aa5">
              {bar.label}
            </text>
          </g>
        );
      })}
    </svg>
  );
}
