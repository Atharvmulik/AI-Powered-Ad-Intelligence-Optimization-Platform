/**
 * SystemHealthHeader
 *
 * Props
 * -----
 * overallStatus : 'operational' | 'degraded' | 'outage' | 'unknown'
 * nfrBadges     : NFRBadgeResponse | null
 * connected     : boolean  - WebSocket connection state
 * liveData      : SystemLiveUpdate | null
 * stale         : boolean  - the last background refresh failed
 */

import { adaptNfrBadges } from '../../utils/systemHealthAdapters'

const OVERALL_STATUS_CONFIG = {
  operational: {
    label:      'All Systems Operational',
    dotColor:   'bg-green-400',
    textColor:  'text-green-400',
  },
  degraded: {
    label:      'Some Systems Degraded',
    dotColor:   'bg-tertiary',
    textColor:  'text-tertiary',
  },
  outage: {
    label:      'Service Outage Detected',
    dotColor:   'bg-error',
    textColor:  'text-error',
  },
  unknown: {
    label:      'Status Unknown',
    dotColor:   'bg-outline-variant',
    textColor:  'text-on-surface-variant',
  },
}

const SystemHealthHeader = ({
  overallStatus = 'unknown',
  nfrBadges = null,
  connected = false,
  liveData = null,
  stale = false,
}) => {
  const statusCfg = OVERALL_STATUS_CONFIG[overallStatus] ?? OVERALL_STATUS_CONFIG.unknown
  const slaBadges = adaptNfrBadges(nfrBadges)
  const metricsDown = liveData?.metrics_available === false

  return (
    <>
      <div className="flex justify-between items-end mb-8">
        <div>
          <p className="text-on-surface-variant font-body-md">Infrastructure performance and AI node health.</p>
        </div>
        <div className="flex items-center gap-3">
          {metricsDown && (
            <span className="text-[10px] font-mono text-error">
              Prometheus unreachable
            </span>
          )}
          {stale && (
            <span className="text-[10px] font-mono text-tertiary">
              Data may be stale
            </span>
          )}
          {/* WebSocket connection indicator */}
          {!connected ? (
            <span className="text-[10px] font-mono text-tertiary animate-pulse">
              Connecting stream...
            </span>
          ) : (
            <span className="text-[10px] font-mono text-green-400 flex items-center gap-1">
              <span className="w-1.5 h-1.5 rounded-full bg-green-400 animate-ping"></span>
              Live Stream Connected
            </span>
          )}
          {/* Overall status badge */}
          <div className="flex items-center gap-2 bg-surface-container px-3 py-1.5 rounded-lg border border-outline-variant">
            <span className={`w-2 h-2 rounded-full ${statusCfg.dotColor} status-pulse`}></span>
            <span className={`font-label-md text-xs uppercase font-mono ${statusCfg.textColor}`}>
              {statusCfg.label}
            </span>
          </div>
        </div>
      </div>

      {/* SLA Summary Row */}
      <div className="flex flex-wrap gap-4 items-center mb-6 pb-2 border-b border-outline-variant">
        {slaBadges.map(({ label, value, icon, valueColor }) => (
          <div key={label} className="flex items-center gap-3 bg-surface-container px-4 py-2 rounded-full">
            <span className={`material-symbols-outlined ${valueColor} text-sm`}>{icon}</span>
            <span className="text-xs font-mono font-bold">{label}</span>
            <span className={`font-mono font-bold ${valueColor}`}>{value}</span>
          </div>
        ))}
      </div>
    </>
  )
}

export default SystemHealthHeader
