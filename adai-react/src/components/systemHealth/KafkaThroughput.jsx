import { useState, useEffect } from 'react'

import { EVENTS_TARGET_EPS, SPARKLINE_POINTS } from '../../constants/systemHealthUi'
import { formatEps, sparklineHeights } from '../../utils/systemHealthAdapters'

/**
 * KafkaThroughput  (shown as "Event Throughput": Kafka is not deployed yet)
 *
 * Props
 * -----
 * kafkaThroughput : KafkaThroughputResponse | null  - from useSystemHealth()
 * liveData        : SystemLiveUpdate | null         - from useSystemHealthWebSocket()
 *
 * The number is events per second persisted by the pipeline.  The live value
 * comes from the WebSocket; the REST value is shown until the first push.
 * The sparkline is the last few live samples, scaled to the window's peak.
 */
const KafkaThroughput = ({ kafkaThroughput = null, liveData = null }) => {
  const [samples, setSamples] = useState([])

  useEffect(() => {
    if (!liveData) return
    setSamples((prev) => [...prev, liveData.events_per_second].slice(-SPARKLINE_POINTS))
  }, [liveData])

  const eps = liveData?.events_per_second ?? kafkaThroughput?.events_per_second ?? null
  const aboveTarget = eps !== null && eps >= EVENTS_TARGET_EPS

  return (
    <div className="glass-card rounded-xl p-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
        <div>
          <h3 className="font-title-lg text-title-lg mb-1">Event Throughput</h3>
          <p className="text-xs text-on-surface-variant">
            Events persisted per second. Dev target &gt; {EVENTS_TARGET_EPS.toLocaleString()}
          </p>
        </div>
        <div className="flex items-center gap-4 flex-wrap">
          <div className="text-3xl font-mono font-bold text-primary">
            {formatEps(eps)}{' '}
            <span className="text-sm text-on-surface-variant">events/sec</span>
          </div>
          {eps !== null && aboveTarget && (
            <span className="text-[10px] bg-green-400/20 text-green-400 px-2 py-1 rounded-full flex items-center gap-1">
              ✓ Above 10K dev target
            </span>
          )}
          {eps !== null && !aboveTarget && (
            <span className="text-[10px] bg-error/20 text-error px-2 py-1 rounded-full flex items-center gap-1">
              ✗ Below 10K dev target
            </span>
          )}
        </div>
      </div>
      <div className="mt-6 flex items-end gap-1 h-12">
        {samples.length === 0 ? (
          <span className="text-xs text-on-surface-variant font-mono">Collecting live samples...</span>
        ) : (
          sparklineHeights(samples).map((height, idx) => (
            <div
              key={idx}
              className="flex-1 bg-primary/40 rounded-t-sm hover:bg-primary transition-all"
              style={{ height: `${height}%` }}
            ></div>
          ))
        )}
      </div>
    </div>
  )
}

export default KafkaThroughput
