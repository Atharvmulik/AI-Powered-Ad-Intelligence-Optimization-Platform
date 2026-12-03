import { useMemo } from 'react'
import { MEMORY_HIGH_THRESHOLD_PCT } from '../../constants/systemHealthUi'
import { adaptMemory, DASH } from '../../utils/systemHealthAdapters'

/**
 * MemoryPressure
 *
 * Props
 * -----
 * liveData : SystemLiveUpdate | null  - from useSystemHealthWebSocket()
 *
 * Memory of the machine running the API, in GiB.  Pressure is the share of
 * memory that is not available to applications.  Cached memory is shown only
 * when the operating system reports it (Windows does not).
 */
const MemoryPressure = ({ liveData = null }) => {
  const mem = useMemo(() => adaptMemory(liveData), [liveData])
  const pct = (gb) => (mem.available ? `${(gb / mem.total) * 100}%` : '0%')

  return (
    <div className="glass-card rounded-xl p-6 flex-1 flex flex-col justify-between">
      <div className="flex justify-between items-center mb-6">
        <h3 className="font-title-lg text-title-lg">Memory Pressure</h3>
        <span className={`font-label-md font-mono text-xs font-bold ${mem.available && mem.percent > MEMORY_HIGH_THRESHOLD_PCT ? 'text-error' : 'text-primary'}`}>
          {mem.available ? `${mem.percent}%` : DASH}
        </span>
      </div>
      <div className="w-full bg-surface-container-highest h-3 rounded-full overflow-hidden flex">
        <div
          className="bg-primary h-full border-r border-background transition-all duration-500"
          style={{ width: mem.available ? pct(mem.used) : '0%' }}
        ></div>
        {mem.available && mem.hasCache && (
          <div
            className="bg-tertiary h-full border-r border-background transition-all duration-500"
            style={{ width: pct(mem.cached) }}
          ></div>
        )}
        <div
          className="bg-surface-variant h-full transition-all duration-500"
          style={{ width: mem.available ? pct(mem.free) : '0%' }}
        ></div>
      </div>
      <div className="mt-4 flex flex-wrap gap-4 text-[10px]">
        {mem.available ? (
          <>
            <div className="flex items-center gap-2">
              <div className="w-2 h-2 rounded-sm bg-primary"></div>
              <span className="font-label-md uppercase font-mono">Used: {mem.used.toFixed(1)} GB</span>
            </div>
            {mem.hasCache && (
              <div className="flex items-center gap-2">
                <div className="w-2 h-2 rounded-sm bg-tertiary"></div>
                <span className="font-label-md uppercase font-mono">Cache: {mem.cached.toFixed(1)} GB</span>
              </div>
            )}
            <div className="flex items-center gap-2">
              <div className="w-2 h-2 rounded-sm bg-surface-variant"></div>
              <span className="font-label-md uppercase font-mono">Free: {mem.free.toFixed(1)} GB</span>
            </div>
            <div className="text-on-surface-variant ml-auto font-mono">Total: {mem.total.toFixed(1)} GB</div>
          </>
        ) : (
          <span className="text-on-surface-variant font-mono">Waiting for memory data...</span>
        )}
      </div>
    </div>
  )
}

export default MemoryPressure
