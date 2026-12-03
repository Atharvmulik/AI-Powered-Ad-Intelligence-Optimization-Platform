import { useMemo, useEffect, useRef } from 'react'

import { AUDIT_LOG_MAX_LINES } from '../../constants/systemHealthUi'
import { adaptAuditEntries } from '../../utils/systemHealthAdapters'

/**
 * AuditLog
 *
 * Props
 * -----
 * auditLog : AuditLogEntry[]  - from useSystemHealth(), refreshed in the background
 *
 * Shows exactly the entries the backend returns, oldest first.  The terminal
 * follows new lines only while you are scrolled to the bottom, so reading
 * older lines is not interrupted by a refresh.
 */
const AuditLog = ({ auditLog = [] }) => {
  const consoleRef = useRef(null)
  const stickToBottom = useRef(true)
  const logs = useMemo(() => adaptAuditEntries(auditLog, AUDIT_LOG_MAX_LINES), [auditLog])

  const handleScroll = () => {
    const el = consoleRef.current
    if (!el) return
    stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24
  }

  useEffect(() => {
    const el = consoleRef.current
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight
  }, [logs])

  return (
    <div className="glass-card rounded-xl overflow-hidden terminal-glow border-l-4 border-l-primary">
      {/* Terminal chrome bar */}
      <div className="px-4 py-2 bg-surface-container-high flex items-center justify-between">
        <div className="flex gap-1.5">
          <div className="w-2.5 h-2.5 rounded-full bg-error/40"></div>
          <div className="w-2.5 h-2.5 rounded-full bg-tertiary/40"></div>
          <div className="w-2.5 h-2.5 rounded-full bg-primary/40"></div>
        </div>
        <span className="text-[10px] font-label-md uppercase tracking-widest text-on-surface-variant font-mono">
          Live Audit Log - system.health.analytics
        </span>
        <span className="material-symbols-outlined text-sm text-on-surface-variant">terminal</span>
      </div>

      {/* Terminal output window */}
      <div
        ref={consoleRef}
        onScroll={handleScroll}
        className="p-4 bg-background/80 font-mono text-xs space-y-2 h-48 overflow-y-auto"
      >
        {logs.length === 0 ? (
          <div className="text-on-surface-variant">No audit events yet.</div>
        ) : (
          logs.map((log) => (
            <div key={log.key} className="flex gap-4 items-start">
              <span className="text-on-surface-variant select-none shrink-0">{log.time}</span>
              <span className={`font-bold select-none shrink-0 ${log.color}`}>[{log.type}]</span>
              <span className="text-on-surface break-all">{log.msg}</span>
            </div>
          ))
        )}
      </div>
    </div>
  )
}

export default AuditLog
