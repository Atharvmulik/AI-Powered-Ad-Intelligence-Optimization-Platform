import { useMemo } from 'react'
import { CPU_HIGH_THRESHOLD_PCT } from '../../constants/systemHealthUi'
import { adaptCpu, DASH } from '../../utils/systemHealthAdapters'

/**
 * CpuUtilization
 *
 * Props
 * -----
 * liveData : SystemLiveUpdate | null  - from useSystemHealthWebSocket()
 *
 * One bar per CPU core of the machine running the API, read from the
 * WebSocket snapshot.  No data means no bars.
 */
const CpuUtilization = ({ liveData = null }) => {
  const cpu = useMemo(() => adaptCpu(liveData), [liveData])

  return (
    <div className="glass-card rounded-xl p-6 flex-1">
      <div className="flex justify-between items-center mb-6">
        <h3 className="font-title-lg text-title-lg">CPU Utilization</h3>
        <span className="font-label-md text-primary font-mono text-xs font-bold">
          {cpu.available ? `${cpu.percent.toFixed(1)}%` : DASH}
        </span>
      </div>
      <div
        className="grid gap-2 h-16 items-end"
        style={{ gridTemplateColumns: `repeat(${Math.max(cpu.bars.length, 1)}, minmax(0, 1fr))` }}
      >
        {cpu.bars.map((value, idx) => {
          const color = value > CPU_HIGH_THRESHOLD_PCT ? 'bg-tertiary' : 'bg-primary/80'
          return (
            <div
              key={idx}
              title={`Core ${idx}: ${value.toFixed(0)}%`}
              className={`${color} rounded transition-all duration-500`}
              style={{ height: `${Math.max(value, 2)}%` }}
            ></div>
          )
        })}
      </div>
      <p className="mt-4 text-xs text-on-surface-variant">
        {cpu.available
          ? `Averaged across ${cpu.bars.length} cores. Peak: core ${cpu.peakCore} at ${cpu.peak.toFixed(0)}%.`
          : 'Waiting for CPU data...'}
      </p>
    </div>
  )
}

export default CpuUtilization
