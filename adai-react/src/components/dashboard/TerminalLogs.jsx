// Dashboard pipeline log fed by the page-level dashboard WebSocket.
// Keeping the socket in useDashboard avoids opening a duplicate connection.
import { useEffect, useRef, useState } from 'react'

export default function TerminalLogs({ connected = false, latestEvent = null, realtimeStatus = 'unknown' }) {
  const terminalEndRef = useRef(null)
  const [logs, setLogs] = useState([])

  useEffect(() => {
    if (!latestEvent) return
    const rawTimestamp = latestEvent.timestamp
    const timestamp = typeof rawTimestamp === 'string' || typeof rawTimestamp === 'number' ? rawTimestamp : Date.now()
    const eventType = latestEvent.event_type ?? 'PREDICTION'
    const details = [
      latestEvent.event_id ? `event_id=${latestEvent.event_id}` : null,
      latestEvent.campaign_id != null ? `campaign=${latestEvent.campaign_id}` : null,
      latestEvent.click_probability != null ? `predicted_ctr=${(Number(latestEvent.click_probability) * 100).toFixed(2)}%` : null,
      latestEvent.fraud_probability != null ? `fraud=${Number(latestEvent.fraud_probability).toFixed(3)}` : null,
    ].filter(Boolean).join(' | ')
    setLogs((prev) => [...prev.slice(-199), {
      timestamp,
      event_type: String(eventType).toUpperCase(),
      message: details || 'Prediction received from Kafka',
    }])
  }, [latestEvent])

  useEffect(() => {
    if (terminalEndRef.current) terminalEndRef.current.scrollTop = terminalEndRef.current.scrollHeight
  }, [logs])

  const statusLabel = !connected ? 'DISCONNECTED' : realtimeStatus === 'degraded' ? 'REDIS DEGRADED' : 'CONNECTED'

  return (
    <div className="lg:col-span-6 bg-surface-container-lowest border border-outline-variant rounded-xl overflow-hidden flex flex-col h-[320px] relative group">
      <div className="px-6 py-3 bg-surface-container flex items-center justify-between border-b border-outline-variant">
        <div className="flex items-center gap-2">
          <span className="material-symbols-outlined text-primary text-lg">terminal</span>
          <h3 className="font-label-md text-label-md text-on-surface">PIPELINE_MONITOR :: v2.4.0</h3>
        </div>
        <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded ${connected && realtimeStatus !== 'degraded' ? 'text-green-400 bg-green-500/10 border border-green-500/20' : 'text-error bg-error/10 border border-error/20'}`}>
          {statusLabel}
        </span>
      </div>
      <div ref={terminalEndRef} className="flex-1 p-4 font-mono text-[11px] leading-relaxed text-on-surface-variant overflow-y-auto terminal-scroll space-y-1" style={{ background: '#050507' }}>
        {logs.length === 0 ? (
          <div className="text-on-surface-variant/70">{connected ? 'Waiting for Kafka prediction events…' : 'Waiting for dashboard connection…'}</div>
        ) : logs.map((log, i) => (
          <div key={`${log.timestamp}-${i}`} className="flex gap-2 font-mono hover:bg-surface-container-low/20 py-0.5 px-1 rounded transition-colors">
            <span className="text-primary font-semibold select-none">[{new Date(log.timestamp).toLocaleTimeString('en-GB', { hour12: false })}]</span>
            <span className="font-extrabold select-none">{log.event_type}:</span>
            <span className="text-on-surface font-medium">{log.message}</span>
          </div>
        ))}
      </div>
    </div>
  )
}
