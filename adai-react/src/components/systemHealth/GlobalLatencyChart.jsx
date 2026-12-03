import { useMemo } from 'react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend,
  ResponsiveContainer, ReferenceLine,
} from 'recharts'

import { LATENCY_SLA_LIMIT_MS, REGION_COLORS } from '../../constants/systemHealthUi'
import { buildLatencyChart } from '../../utils/systemHealthAdapters'

/**
 * GlobalLatencyChart
 *
 * Props
 * -----
 * latencyTrend : LatencyTrendResponse[]  - from useSystemHealth()
 *
 * Draws one line per region the backend reports, hourly, in the viewer's own
 * time zone.  With no history yet it says so; it never draws made-up data.
 */
const GlobalLatencyChart = ({ latencyTrend = [] }) => {
  const { rows, series } = useMemo(() => buildLatencyChart(latencyTrend), [latencyTrend])
  const fewPoints = rows.length < 4   // a lone point has no line, so draw dots

  return (
    <div className="col-span-12 lg:col-span-7 glass-card rounded-xl p-6 min-h-[300px] flex flex-col">
      <div className="flex justify-between items-center mb-6">
        <div>
          <h3 className="font-title-lg text-title-lg">Global Latency (P99)</h3>
          <p className="text-xs text-on-surface-variant">P99 ad-decision time, hourly</p>
        </div>
        <div className="flex gap-2">
          {series.map((s, i) => (
            <span
              key={s.key}
              className="px-2 py-1 bg-surface-container-highest rounded text-[10px] font-label-md font-mono"
              style={{ color: REGION_COLORS[i % REGION_COLORS.length] }}
            >
              {s.name}
            </span>
          ))}
        </div>
      </div>
      <div className="flex-1 w-full h-[200px]">
        {rows.length === 0 ? (
          <div className="h-full flex items-center justify-center text-xs text-on-surface-variant font-mono text-center">
            No latency history yet. Prometheus is still collecting data.
          </div>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={rows}>
              <CartesianGrid strokeDasharray="3 3" stroke="#2c2c2c" />
              <XAxis dataKey="time" stroke="#9e9e9e" fontSize={10} tickMargin={8} />
              <YAxis
                stroke="#9e9e9e"
                fontSize={10}
                domain={[0, (dataMax) => Math.max(LATENCY_SLA_LIMIT_MS * 1.2, Math.ceil(dataMax * 1.15))]}
                label={{ value: 'ms', angle: -90, position: 'insideLeft', style: { fill: '#9e9e9e', fontSize: 10 } }}
              />
              <Tooltip
                contentStyle={{ backgroundColor: '#1e1e1e', borderColor: '#333', color: '#fff' }}
                formatter={(value) => `${Number(value).toFixed(0)} ms`}
              />
              <Legend wrapperStyle={{ fontSize: '10px' }} />
              <ReferenceLine
                y={LATENCY_SLA_LIMIT_MS}
                stroke="#ef4444"
                strokeDasharray="3 3"
                label={{ value: `SLA Limit (${LATENCY_SLA_LIMIT_MS}ms)`, fill: '#ef4444', fontSize: 9, position: 'right' }}
              />
              {series.map((s, i) => (
                <Line
                  key={s.key}
                  type="monotone"
                  dataKey={s.key}
                  name={s.name}
                  stroke={REGION_COLORS[i % REGION_COLORS.length]}
                  strokeWidth={2}
                  dot={fewPoints ? { r: 3 } : false}
                  connectNulls
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        )}
      </div>
    </div>
  )
}

export default GlobalLatencyChart
